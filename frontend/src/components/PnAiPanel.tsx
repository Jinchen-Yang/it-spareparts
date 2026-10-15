import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Collapse, Empty, Space, Spin, Tag, Typography } from "antd";
import { ReloadOutlined, ThunderboltOutlined } from "@ant-design/icons";
import { ApiError, getPn, type Pn } from "../api";
import { getAgentRun, getResearchHistory, refillPn, retryResearch, type AgentRun, type ManualResearchInput, type ResearchCapability, type ResearchHistory } from "../api/agents";
import { categoryLabel, parameterLabel, parameterValue } from "./productValues";
import { useCloudService } from "./CloudServiceProvider";
import { useAuth } from "../auth/AuthContext";

const fields: Record<string, string> = { brand: "品牌", manufacturer: "制造商", category_major: "品类大类", category_minor: "品类小类", summary: "商品简介", specs: "参数", good_title: "好件标题", good_description: "好件描述", bad_title: "坏件标题", bad_description: "坏件描述" };
const nodes: Record<string, string> = { search: "检索资料", discover_images: "寻找来源网页图片", classify: "核对品牌与参数", reference: "查看参考描述", summarize: "整理商品描述", find_images: "选择图片候选", score: "评估可信度", import_image: "获取图片", visual_check: "核对图片与水印", reserve_image: "准备图片归档", publish_image: "保存图片结果", clean_images: "处理图片副本" };
const jobLabels = { queued: "等待处理", running: "补全中", done: "已完成", failed: "处理失败", paused: "待人工触发", cancelled: "已取消" };
const runLabels = { running: "进行中", done: "已完成", failed: "本次未完成", expired: "本次已中断" };
function runLabel(status: AgentRun["status"], cloudState?: "ready" | "paused") {
  if (status === "waiting_cloud") return cloudState === "paused" ? "等待云服务恢复" : cloudState === "ready" ? "排队续跑" : "等待续跑";
  return runLabels[status];
}
const percent = (value: number) => new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 4 }).format(value);
const time = (value: string) => new Intl.DateTimeFormat("zh-CN", { timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "short", hour12: false }).format(new Date(value));
const text = (value: unknown) => typeof value === "string" ? value : JSON.stringify(value, null, 2) ?? "";
const fieldLabel = (field: string) => field.startsWith("specs.") ? `参数 · ${parameterLabel(field.slice(6))}` : fields[field] || field;
function proposalText(field: string, value: unknown): string {
  if (field === "specs" && value && typeof value === "object" && !Array.isArray(value)) return Object.entries(value).map(([key, entry]) => `${parameterLabel(key)}：${parameterValue(key, entry)}`).join("\n");
  if (field.startsWith("specs.")) return parameterValue(field.slice(6), value);
  return field.startsWith("category_") && typeof value === "string" ? categoryLabel(value) : text(value);
}

/** 模型内容只作为文字；来源仅允许普通网页链接，不把图片源地址渲染成自动请求。 */
export function safeSourceUrl(value: string): string | null {
  try { const url = new URL(value); return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : null; }
  catch { return null; }
}
function Sources({ urls }: { urls: string[] }) {
  const safe = Array.from(new Set(urls.map(safeSourceUrl).filter((url): url is string => !!url)));
  return safe.length ? <Space wrap className="ai-sources">{safe.map((url, index) => <a key={url} href={url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer" title={url}>来源 {index + 1} · {new URL(url).hostname}</a>)}</Space> : <Typography.Text type="secondary">无可用网页来源</Typography.Text>;
}

function RunDetails({ initial }: { initial: AgentRun }) {
  const cloudService = useCloudService();
  const [run, setRun] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => { setRun(initial); }, [initial]);
  useEffect(() => () => controller.current?.abort(), []);
  async function refresh() {
    controller.current?.abort(); const request = new AbortController(); controller.current = request;
    setRefreshing(true); setError(null);
    try { const result = await getAgentRun(run.id, request.signal); if (!request.signal.aborted) setRun(result); }
    catch (reason) { if (!request.signal.aborted) setError(reason instanceof Error ? reason.message : "读取记录失败"); }
    finally { if (!request.signal.aborted) setRefreshing(false); }
  }
  const proposals = run.result.fields || [];
  return <div className="ai-run-details">
    <Space wrap><Tag>{runLabel(run.status, cloudService?.state)}</Tag><Typography.Text type="secondary">本次阈值：严格大于 {percent(run.threshold)} · 用量：{run.cost_tokens} 词元</Typography.Text><Button size="small" loading={refreshing} onClick={() => void refresh()}>刷新本次记录</Button></Space>
    {run.error && <Alert className="form-alert" type="warning" showIcon message={run.error} />}
    {error && <Alert className="form-alert" type="error" message={error} />}
    {run.result.missing_image && <Alert className="form-alert" type="info" message="这个 PN 仍缺少图集图片，可查看候选图或补拍。" />}
    {proposals.length > 0 && <ul className="ai-field-results" aria-label="补全字段结果">{proposals.map((item) => {
      const applied = run.result.applied_fields?.includes(item.field);
      const skipped = run.result.skipped_fields?.includes(item.field);
      const label = applied ? "已写入商品" : skipped && item.eligible ? "保留现有资料" : "待人工核对";
      return <li key={item.field}><div><strong>{fieldLabel(item.field)}</strong><Tag color={applied ? "green" : "default"}>{label}</Tag><span>可信度 {percent(item.confidence)}</span></div><pre className="ai-record-text">{proposalText(item.field, item.value)}</pre><Sources urls={item.source_urls} /></li>;
    })}</ul>}
    {(run.result.image_results?.length || 0) > 0 && <ul className="ai-image-results" aria-label="抓图结果">{run.result.image_results!.map((item, index) => <li key={`${item.image_id || item.source_url}:${index}`}><Tag color={item.status === "gallery" ? "green" : item.status === "failed" ? "red" : "default"}>{item.status === "gallery" ? "已加入图集" : item.status === "candidate" ? "待核对候选图" : item.status === "failed" ? "抓图未完成" : item.status === "deleted" ? "保留此前删除状态" : "图片已处理"}</Tag>{item.duplicate && <span>已有同图</span>}{item.preserved_original_image_id && <span>处理后的副本另存，原图已保留</span>}{item.error && <div className="ai-run-error">{item.error}</div>}<Sources urls={item.source_url ? [item.source_url] : []} /></li>)}</ul>}
    {(run.result.images?.length || 0) > 0 && <details className="ai-extra"><summary>图片来源与候选建议（{run.result.images!.length}）</summary><ul>{run.result.images!.map((item, index) => <li key={`${item.url}:${index}`}><span>候选 {index + 1} · 可信度 {percent(item.confidence)} · {item.eligible ? "进入图片复核" : "待人工核对"}</span>{item.has_foreign_watermark && <Tag color="orange">含他人水印</Tag>}<Sources urls={[item.source_url]} /></li>)}</ul></details>}
    <details className="ai-extra"><summary>运行过程（{run.steps.length} 步）与模型</summary><ul className="ai-models">{Object.entries(run.models).map(([role, model]) => <li key={role}>{role === "search" ? "检索" : role === "text" ? "文字" : role === "vision" ? "视觉" : role}：{model.provider || "未记录"} / {model.model || "未记录"}</li>)}</ul><ol className="ai-steps">{run.steps.map((step, index) => <li key={index}><details><summary>{nodes[step.node] || step.node}{step.error ? " · 未完成" : ""}</summary>{step.error && <p className="ai-run-error">{step.error}</p>}{step.input !== undefined && <><strong>输入</strong><pre className="ai-record-text">{text(step.input)}</pre></>}{step.output !== undefined && <><strong>结果</strong><pre className="ai-record-text">{text(step.output)}</pre></>}</details></li>)}</ol></details>
  </div>;
}

type PnAiPanelProps = { pnId: string; onPnChange: (pn: Pn) => void | boolean };
export default function PnAiPanel(props: PnAiPanelProps) {
  const { user } = useAuth();
  return user ? <ManualResearchPanel key={`${user.id}:${props.pnId}`} {...props} /> : null;
}

function ManualResearchPanel({ pnId, onPnChange }: PnAiPanelProps) {
  const cloudService = useCloudService();
  const [history, setHistory] = useState<ResearchHistory | null>(null);
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState<Partial<Record<ResearchCapability, boolean>>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [pollStopped, setPollStopped] = useState(false);
  const [pollVersion, setPollVersion] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const createControllers = useRef<Partial<Record<ResearchCapability, AbortController>>>({});
  // 网络结果不明时保留原请求，下一次人工点击只重放同一内容。
  const pendingRequests = useRef<Partial<Record<ResearchCapability, { input: ManualResearchInput; jobId?: string }>>>({});
  const callback = useRef(onPnChange); callback.current = onPnChange;
  const lastSynced = useRef("");
  const historyRef = useRef<ResearchHistory | null>(null);
  const productSyncPending = useRef(false);
  const latestActive = history?.latest_job?.status === "queued" || history?.latest_job?.status === "running";
  const activeJobs = history?.active_jobs ?? (latestActive && history?.latest_job ? [history.latest_job] : []);
  const active = activeJobs.length > 0;
  const visibleJobs = active ? activeJobs : history?.latest_job && !(history.active_jobs && latestActive) ? [history.latest_job] : [];
  // 旧响应只知道一条任务，不能据此承诺另一能力空闲。
  const capabilityActive = (capability: ResearchCapability) => activeJobs.some((item) => !history?.active_jobs || !item.capabilities?.length || item.capabilities.includes(capability));
  const retryJob = (capability: ResearchCapability) => history?.latest_job?.status === "failed" && history.latest_job.capabilities?.length === 1 && history.latest_job.capabilities[0] === capability ? history.latest_job : undefined;
  const recoveryActive = history?.image_recoveries?.some((item) => item.status === "pending" || item.status === "running");
  const cloudPaused = cloudService?.state === "paused";
  const waitingResume = activeJobs.some((item) => history?.runs.some((run) => run.job_id === item.id && run.status === "waiting_cloud"));
  const waitingCloud = cloudPaused && waitingResume;

  const refresh = useCallback(async (recentOnly = false) => {
    controller.current?.abort(); const request = new AbortController(); controller.current = request;
    setError(null);
    try {
      const result = await getResearchHistory(pnId, request.signal, recentOnly ? 2 : 20);
      if (request.signal.aborted) return false;
      const previous = historyRef.current;
      const activity = (value: ResearchHistory | null) => value?.active_jobs?.map((item) => [item.id, item.status, item.capabilities]);
      const activityChanged = !!previous && !!result.active_jobs && JSON.stringify(activity(previous)) !== JSON.stringify(activity(result));
      const disappearedJobs = new Set(previous?.active_jobs?.filter((item) => result.active_jobs && !result.active_jobs.some((active) => active.id === item.id)).map((item) => item.id));
      // 新尝试可能占满最近两条；按已知 run 精确回读，不能把离开活动列表猜成成功。
      const knownRuns = [...result.runs, ...(previous?.runs.filter((run) => !result.runs.some((current) => current.id === run.id)) ?? [])];
      const missingRuns = knownRuns.filter((run) => disappearedJobs.has(run.job_id) && ["running", "waiting_cloud"].includes(run.status));
      const details = await Promise.all(missingRuns.filter((run, index) => missingRuns.findIndex((item) => item.job_id === run.job_id) === index).slice(0, 2).map((run) => getAgentRun(run.id, request.signal)));
      if (request.signal.aborted) return false;
      const freshRuns = [...result.runs.filter((run) => !details.some((detail) => detail.id === run.id)), ...details];
      const current = { ...result, runs: [...freshRuns, ...(recentOnly && previous ? previous.runs.filter((run) => !freshRuns.some((fresh) => fresh.id === run.id)) : [])].sort((left, right) => Date.parse(right.created_at) - Date.parse(left.created_at)).slice(0, 20) };
      historyRef.current = current;
      setHistory(current);
      productSyncPending.current ||= activityChanged;
      const signature = JSON.stringify([result.latest_job?.id, result.latest_job?.status, activity(result), current.runs.map((run) => [run.id, run.status, run.result.applied_fields, run.result.image_results?.length]), result.image_recoveries]);
      if (productSyncPending.current || signature !== lastSynced.current && (current.runs.some((run) => run.result.applied_fields?.length || run.result.image_results?.length || run.finished_at) || result.image_recoveries?.some((item) => item.status === "done"))) {
        const pn = await getPn(pnId, request.signal);
        if (request.signal.aborted) return false;
        // 编辑中的页面可暂缓接收；保留待同步状态，后续刷新重新读取最新 PN。
        if (callback.current(pn) !== false) { lastSynced.current = signature; productSyncPending.current = false; }
      }
      return true;
    } catch (reason) {
      if (!request.signal.aborted) { setError(reason instanceof Error ? reason.message : "读取补全记录失败，请重试。"); setPollStopped(true); }
      return false;
    } finally { if (!request.signal.aborted) setLoading(false); }
  }, [pnId]);

  useEffect(() => { setLoading(true); setHistory(null); historyRef.current = null; productSyncPending.current = false; lastSynced.current = ""; void refresh(); return () => { controller.current?.abort(); Object.values(createControllers.current).forEach((request) => request.abort()); }; }, [refresh]);
  useEffect(() => {
    if (!active && !recoveryActive) return;
    let stopped = false, count = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      clearTimeout(timer);
      if (stopped || document.hidden) return;
      if (count >= 24) { setPollStopped(true); return; }
      timer = setTimeout(async () => { count += 1; if (await refresh(true)) schedule(); }, 5_000);
    };
    setPollStopped(false); schedule(); document.addEventListener("visibilitychange", schedule);
    return () => { stopped = true; clearTimeout(timer); document.removeEventListener("visibilitychange", schedule); };
  }, [active, recoveryActive, refresh, pollVersion, cloudPaused]);

  async function refill(capability: ResearchCapability) {
    if (createControllers.current[capability] || capabilityActive(capability) || !history || capability === "images" && cloudPaused) return;
    const pending: { input: ManualResearchInput; jobId?: string } = pendingRequests.current[capability] ?? {
      input: { request_id: crypto.randomUUID(), capabilities: [capability], max_searches: 2 },
      ...(retryJob(capability) ? { jobId: retryJob(capability)!.id } : {}),
    };
    pendingRequests.current[capability] = pending;
    const request = new AbortController(); createControllers.current[capability] = request;
    setCreating((value) => ({ ...value, [capability]: true })); setError(null); setNotice(null);
    try {
      const result = pending.jobId
        ? await retryResearch(pnId, { ...pending.input, job_id: pending.jobId }, request.signal)
        : await refillPn(pnId, pending.input, request.signal);
      if (request.signal.aborted) return;
      delete pendingRequests.current[capability];
      setNotice(result.message); setHistory((value) => value ? { ...value, latest_job: result.job, ...(value.active_jobs ? { active_jobs: [...value.active_jobs.filter((item) => item.id !== result.job.id), ...(["queued", "running"].includes(result.job.status) ? [result.job] : [])] } : {}) } : value);
      setPollVersion((value) => value + 1); await refresh();
    } catch (reason) {
      if (!request.signal.aborted) {
        // 已明确拒绝的请求不会执行；先回读其他员工的新任务，再由人重新点击。
        // 连接、超时或服务器响应不明仍沿用原请求，避免重复执行。
        if (reason instanceof ApiError && [401, 403, 404, 409, 422, 429].includes(reason.status)) {
          delete pendingRequests.current[capability];
          await refresh();
        }
        if (!request.signal.aborted) setError(reason instanceof Error ? reason.message : "补全请求失败，请重试。");
      }
    }
    finally {
      if (createControllers.current[capability] === request) delete createControllers.current[capability];
      if (!request.signal.aborted) setCreating((value) => ({ ...value, [capability]: false }));
    }
  }

  return <Card title="智能补全与找图" className="pn-ai-panel" extra={<Button icon={<ReloadOutlined aria-hidden="true" />} size="small" onClick={() => { setPollVersion((value) => value + 1); void refresh(); }}>刷新记录</Button>}>
    <Typography.Paragraph type="secondary">{history ? `可信度严格大于 ${percent(history.threshold)} 的资料才可自动填入` : "达到配置的可信度要求后，资料才可自动填入"}，人工确认的字段优先保留。只有点击才联网研究；补文字与找图片分别发起，结果只保存在商城，不自动提交主数据库。图片经复核后进入图集或候选区，原研究记录保留。</Typography.Paragraph>
    <Space wrap><Button icon={<ThunderboltOutlined aria-hidden="true" />} loading={creating.text} disabled={loading || creating.text || capabilityActive("text") || !history} onClick={() => void refill("text")}>{retryJob("text") ? "重试文字补全" : "补全文字资料"}</Button><Button loading={creating.images} disabled={loading || creating.images || capabilityActive("images") || !history || cloudPaused} onClick={() => void refill("images")}>{retryJob("images") ? "重试找图" : "查找图片"}</Button>{visibleJobs.map((item) => {
      const waiting = ["queued", "running"].includes(item.status) && history?.runs.some((run) => run.job_id === item.id && run.status === "waiting_cloud");
      return <Tag key={item.id} color={waiting && cloudPaused ? "warning" : ["queued", "running"].includes(item.status) ? "processing" : item.status === "failed" ? "red" : "default"}>{history?.active_jobs && item.capabilities?.length ? `${item.capabilities.map((capability) => capability === "text" ? "文字" : "图片").join("、")} · ` : ""}{waiting ? runLabel("waiting_cloud", cloudService?.state) : jobLabels[item.status]}</Tag>;
    })}</Space>
    {cloudPaused && <Typography.Paragraph type="secondary">图片云服务暂停，暂不能发起找图；文字补全仍可单独发起。</Typography.Paragraph>}
    {loading && <div className="ai-loading" role="status"><Spin size="small" /> 正在读取补全记录…</div>}
    {notice && <Alert className="ai-alert" type="info" showIcon message={notice} />}
    {error && <Alert className="ai-alert" type="error" showIcon message={error} />}
    {history?.latest_job?.error && <Alert className="ai-alert" type="warning" showIcon message={history.latest_job.error} />}
    {!!history?.image_recoveries?.length && <section className="ai-alert" aria-label="图片恢复记录">
      <Typography.Text strong>图片恢复记录</Typography.Text>
      <ul className="ai-image-results">{history.image_recoveries.map((item) => <li key={item.image_id}>
        <Tag color={item.status === "failed" ? "red" : item.status === "done" ? "green" : "default"}>{({ pending: "等待恢复", running: "恢复中", done: "已收尾", failed: "恢复未完成", skipped: "保留当前记录" })[item.status]}</Tag>
        <span>{item.message}</span>
      </li>)}</ul>
      {recoveryActive && <Typography.Paragraph type="secondary">{cloudPaused ? "云服务恢复后继续校验图片。" : "后台正在核对原图；通过后进入候选区，不会直接替换正式图库。"}{pollStopped ? " 可手动刷新查看最新结果。" : ""}</Typography.Paragraph>}
    </section>}
    {active && <Typography.Paragraph className="ai-poll-note" type="secondary">{waitingCloud ? "已完成的资料和图片进度已保留，云服务恢复后继续本次任务。" : waitingResume ? cloudService?.state === "ready" ? "云服务已恢复，等待继续原任务；已完成的资料和图片进度已保留。" : "正在确认云服务状态，原任务进度已保留，等待续跑。" : pollStopped ? "任务仍在后台处理，可手动刷新记录查看进度。" : "任务在后台处理，本页会短时自动刷新。"}</Typography.Paragraph>}
    {!loading && history && (history.runs.length ? <Collapse className="ai-history" items={history.runs.map((run) => ({ key: run.id, label: <span>{time(run.created_at)} · 第 {run.attempt} 次 · {runLabel(run.status, cloudService?.state)}</span>, children: <RunDetails initial={run} /> }))} /> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={active ? "等待开始处理，稍后可查看来源和过程" : "暂无补全记录；点击补全文字或查找图片后才开始研究"} />)}
  </Card>;
}
