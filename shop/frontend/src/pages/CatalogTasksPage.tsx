import { useEffect, useMemo, useRef, useState } from "react";
import { Button, Empty, Input, Pagination, Select, Space, Spin, Table, Tag, Typography } from "antd";
import { DownOutlined, RightOutlined } from "@ant-design/icons";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { prefetchProduct, usePageCache } from "../cache/PageCache";
import { useAuth } from "../auth/AuthContext";
import { assignCatalogTask, getCatalogAssignees, listCatalogTasks, type CatalogTask, type CatalogTaskQuery } from "../api/catalogTasks";
import RequestError from "../components/RequestError";
import { tokens } from "../tokens";

const reasons: Record<string, string> = { missing: "尚未填写", manual_empty: "人工明确留空，自动补全受保护", invalid_or_missing_unit: "数值或单位待核对", source_conflict: "来源不一致", upstream_review: "上游标记待核对" };
// 详情/状态/负责人为固定宽度；容器放不下「PN 最小宽 + 三列」时（如 320 宽手机）把负责人并入 PN 列，避免 PN 被挤成一字一行。
const DETAIL_WIDTH = tokens.space.xxl + tokens.space.lg + tokens.space.md;
const STATUS_WIDTH = tokens.space.xxl * 3;
const ASSIGNEE_WIDTH = tokens.space.xxl * 2 + tokens.space.lg;
const PN_MIN_WIDTH = tokens.space.xxl * 3 + tokens.space.lg;
export default function CatalogTasksPage() {
  const { user } = useAuth();
  const [params, setParams] = useSearchParams();
  const scope = params.get("scope") === "all" ? "all" as const : "default" as const;
  const [text, setText] = useState("");
  const [composing, setComposing] = useState(false);
  const [query, setQuery] = useState<CatalogTaskQuery>({ status: "incomplete", page: 1 });
  const effectiveQuery = useMemo<CatalogTaskQuery>(() => ({ ...query, scope }), [query, scope]);
  const cache = usePageCache();
  const listing = useQuery({ queryKey: ["catalog-tasks", effectiveQuery], queryFn: ({ signal }) => listCatalogTasks(effectiveQuery, signal), refetchOnMount: "always", refetchInterval: 15_000 }, cache);
  const staff = useQuery({ queryKey: ["catalog-assignees"], queryFn: ({ signal }) => getCatalogAssignees(signal), staleTime: 60_000 }, cache);
  const tasks = listing.data?.items || [], total = listing.data?.total || 0;
  const people = staff.data?.items || [], loading = listing.isPending;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const mutation = useRef<AbortController | null>(null);
  const section = useRef<HTMLElement>(null);
  const [sectionWidth, setSectionWidth] = useState(0);
  useEffect(() => {
    const element = section.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setSectionWidth(entry.contentRect.width));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const compact = sectionWidth > 0 && sectionWidth < PN_MIN_WIDTH + DETAIL_WIDTH + STATUS_WIDTH + ASSIGNEE_WIDTH;

  useEffect(() => { if (composing) return; const timer = setTimeout(() => setQuery((value) => ({ ...value, q: text || undefined, page: 1 })), 200); return () => clearTimeout(timer); }, [text, composing]);
  useEffect(() => () => mutation.current?.abort(), []);
  async function assign(task: CatalogTask, assigneeId: string | null) {
    if (busy) return;
    const controller = new AbortController(); mutation.current = controller; setBusy(task.pn_id); setError(null);
    try { await assignCatalogTask(task.pn_id, { expected_revision: task.assignment_revision, assignee_id: assigneeId }, controller.signal); if (!controller.signal.aborted) void listing.refetch({ cancelRefetch: false }); }
    catch (reason) { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "分派失败，请刷新后核对负责人"); }
    finally { if (!controller.signal.aborted) setBusy(null); }
  }
  function filter(value: Partial<CatalogTaskQuery>) { setQuery((previous) => ({ ...previous, ...value, page: 1 })); }
  return <section ref={section} className="stack" aria-labelledby="catalog-tasks-heading">
    <div className="page-header"><div><h1 id="catalog-tasks-heading">资料待办</h1><p className="sub">按 PN 协作完善商品资料；文字缺项与图片任务分别处理。</p></div><Button onClick={() => { setError(null); void listing.refetch(); }}>刷新待办</Button></div>
    <Space wrap>
      <Input aria-label="搜索资料待办" value={text} placeholder="PN、描述或参数" onChange={(event) => setText(event.target.value)} onCompositionStart={() => setComposing(true)} onCompositionEnd={(event) => { setComposing(false); setText(event.currentTarget.value); }} />
      <Select aria-label="资料完整度" value={query.status} style={{ width: 150 }} onChange={(status) => filter({ status })} options={[{ value: "incomplete", label: "有缺项或冲突" }, { value: "complete", label: "资料完整" }, { value: "all", label: "全部资料" }]} />
      <Select aria-label="负责人筛选" allowClear placeholder="全部负责人" value={query.assignee} style={{ width: 160 }} onChange={(assignee) => filter({ assignee })} options={[{ value: "me", label: "我负责的" }, { value: "unassigned", label: "未认领" }, ...people.map((person) => ({ value: person.id, label: person.display_name }))]} />
      <Select aria-label="待办原因" allowClear placeholder="全部原因" value={query.reason} style={{ width: 150 }} onChange={(reason) => filter({ reason })} options={[{ value: "missing", label: "资料缺项" }, { value: "conflict", label: "来源冲突" }]} />
      <Select aria-label="待办范围" value={scope} style={{ width: 220 }} onChange={(value) => { const next = new URLSearchParams(params); if (value === "all") next.set("scope", "all"); else next.delete("scope"); setParams(next); setQuery((previous) => ({ ...previous, page: 1 })); }} options={[{ value: "default", label: "有库存 / 待核对 / 已指派" }, { value: "all", label: "全部 PN" }]} />
    </Space>
    {error && <RequestError className="" message={error} onRetry={() => { setError(null); void listing.refetch(); }} />}
    {listing.error && <RequestError className="" message={listing.error.message} onRetry={() => void listing.refetch()} />}
    {staff.error && <RequestError className="" message={staff.error.message} onRetry={() => void staff.refetch()} />}
    {loading ? <div role="status"><Spin /> 正在读取资料待办…</div> : !tasks.length ? <Empty description={scope === "all" || query.q || query.assignee || query.reason || query.status === "complete" ? "没有符合条件的资料待办" : "没有符合条件的资料待办；零库存 PN 未列入默认范围，可切换「全部 PN」查看"} /> : <Table<CatalogTask>
      className="catalog-tasks-table" size="small" tableLayout="fixed" rowKey="pn_id" dataSource={tasks} pagination={false}
      columns={[
        { title: compact ? "PN / 负责人" : "PN", key: "pn", render: (_, task) => <><Link to={`/pn/${encodeURIComponent(task.pn_id)}`} onMouseEnter={() => prefetchProduct(cache, task.pn_id)} onFocus={() => prefetchProduct(cache, task.pn_id)}>{task.pn_display}</Link>{compact && <div><Typography.Text type="secondary">{task.assignee?.display_name || "未认领"}</Typography.Text></div>}</> },
        { title: "状态", key: "status", width: STATUS_WIDTH, render: (_, task) => <Tag color={task.completeness.complete ? "green" : "orange"}>{task.completeness.complete ? "资料完整" : "待完善"}</Tag> },
        ...(compact ? [] : [{ title: "负责人", key: "assignee", width: ASSIGNEE_WIDTH, render: (_: unknown, task: CatalogTask) => task.assignee?.display_name || "未认领" }]),
      ]}
      expandable={{
        columnTitle: "详情",
        columnWidth: DETAIL_WIDTH,
        expandIcon: ({ expanded, onExpand, record }) => <Button className="catalog-task-expand" type="text" aria-label={`${expanded ? "收起" : "展开"} ${record.pn_display}`} aria-expanded={expanded} icon={expanded ? <DownOutlined /> : <RightOutlined />} onClick={(event) => onExpand(record, event)} />,
        expandedRowRender: (task) => <div className="stack">
          <Typography.Paragraph>{task.summary || "商品简介待填"}</Typography.Paragraph>
          <ul>{[...task.completeness.missing_fields, ...task.completeness.conflicts].map((issue) => <li key={`${issue.reason}:${issue.field}`}><strong>{issue.label}</strong> · {reasons[issue.reason] || issue.reason}{issue.source ? ` · 来源：${issue.source}` : ""}</li>)}</ul>
          <Space wrap><span>负责人：{task.assignee?.display_name || "未认领"}</span><Button disabled={!!busy || task.assignee?.id === user?.id} loading={busy === task.pn_id} onClick={() => void assign(task, user!.id)}>我来处理</Button><Select aria-label={`分派 ${task.pn_display}`} allowClear placeholder="分派给员工" style={{ width: 150 }} disabled={!!busy} value={task.assignee?.id} onChange={(value) => void assign(task, value ?? null)} options={people.map((person) => ({ value: person.id, label: person.display_name }))} /><Link to={`/pn/${encodeURIComponent(task.pn_id)}`} onMouseEnter={() => prefetchProduct(cache, task.pn_id)} onFocus={() => prefetchProduct(cache, task.pn_id)}>核对并编辑资料</Link></Space>
        </div>,
      }}
    />}
    {!!tasks.length && <Pagination current={query.page || 1} pageSize={20} total={total} showSizeChanger={false} onChange={(page) => setQuery((previous) => ({ ...previous, page }))} />}
  </section>;
}
