import { useEffect, useRef, useState } from "react";
import { Alert, Button, Card, Empty, Input, Pagination, Select, Space, Spin, Tag, Typography } from "antd";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthContext";
import { assignCatalogTask, getCatalogAssignees, listCatalogTasks, type CatalogAssignee, type CatalogTask, type CatalogTaskQuery } from "../api/catalogTasks";

const reasons: Record<string, string> = { missing: "尚未填写", manual_empty: "人工明确留空，自动补全受保护", invalid_or_missing_unit: "数值或单位待核对", source_conflict: "来源不一致", upstream_review: "上游标记待核对" };
export default function CatalogTasksPage() {
  const { user } = useAuth();
  const [text, setText] = useState("");
  const [composing, setComposing] = useState(false);
  const [query, setQuery] = useState<CatalogTaskQuery>({ status: "incomplete", page: 1 });
  const [tasks, setTasks] = useState<CatalogTask[]>([]);
  const [people, setPeople] = useState<CatalogAssignee[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  const mutation = useRef<AbortController | null>(null);
  useEffect(() => { const controller = new AbortController(); void getCatalogAssignees(controller.signal).then((value) => { if (!controller.signal.aborted) setPeople(value.items); }).catch((reason) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "员工列表未读取"); }); return () => controller.abort(); }, []);
  useEffect(() => { if (composing) return; const timer = setTimeout(() => setQuery((value) => ({ ...value, q: text, page: 1 })), 200); return () => clearTimeout(timer); }, [text, composing]);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(null);
    void listCatalogTasks(query, controller.signal).then((value) => { if (!controller.signal.aborted) { setTasks(value.items); setTotal(value.total); } }).catch((reason) => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "资料待办读取失败"); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [query, version]);
  useEffect(() => () => mutation.current?.abort(), []);
  async function assign(task: CatalogTask, assigneeId: string | null) {
    if (busy) return;
    const controller = new AbortController(); mutation.current = controller; setBusy(task.pn_id); setError(null);
    try { await assignCatalogTask(task.pn_id, { expected_revision: task.assignment_revision, assignee_id: assigneeId }, controller.signal); if (!controller.signal.aborted) setVersion((value) => value + 1); }
    catch (reason) { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "分派失败，请刷新后核对负责人"); }
    finally { if (!controller.signal.aborted) setBusy(null); }
  }
  function filter(value: Partial<CatalogTaskQuery>) { setQuery((previous) => ({ ...previous, ...value, page: 1 })); }
  return <section aria-labelledby="catalog-tasks-heading">
    <div className="page-header"><div><h1 id="catalog-tasks-heading">资料待办</h1><p className="sub">按 PN 协作完善商品资料；文字缺项与图片任务分别处理。</p></div><Button onClick={() => setVersion((value) => value + 1)}>刷新待办</Button></div>
    <Space wrap className="form-alert">
      <Input aria-label="搜索资料待办" value={text} placeholder="PN、描述或参数" onChange={(event) => setText(event.target.value)} onCompositionStart={() => setComposing(true)} onCompositionEnd={(event) => { setComposing(false); setText(event.currentTarget.value); }} />
      <Select aria-label="资料完整度" value={query.status} style={{ width: 150 }} onChange={(status) => filter({ status })} options={[{ value: "incomplete", label: "有缺项或冲突" }, { value: "complete", label: "资料完整" }, { value: "all", label: "全部资料" }]} />
      <Select aria-label="负责人筛选" allowClear placeholder="全部负责人" value={query.assignee} style={{ width: 160 }} onChange={(assignee) => filter({ assignee })} options={[{ value: "me", label: "我负责的" }, { value: "unassigned", label: "未认领" }, ...people.map((person) => ({ value: person.id, label: person.display_name }))]} />
      <Select aria-label="待办原因" allowClear placeholder="全部原因" value={query.reason} style={{ width: 150 }} onChange={(reason) => filter({ reason })} options={[{ value: "missing", label: "资料缺项" }, { value: "conflict", label: "来源冲突" }]} />
    </Space>
    {error && <Alert type="error" showIcon message={error} className="form-alert" />}
    {loading ? <div role="status"><Spin /> 正在读取资料待办…</div> : !tasks.length ? <Empty description="没有符合条件的资料待办" /> : tasks.map((task) => <Card key={task.pn_id} className="form-alert" title={<Link to={`/pn/${encodeURIComponent(task.pn_id)}`}>{task.pn_display}</Link>} extra={<Tag color={task.completeness.complete ? "green" : "orange"}>{task.completeness.complete ? "资料完整" : "待完善"}</Tag>}>
      <Typography.Paragraph>{task.summary || "商品简介待填"}</Typography.Paragraph>
      <ul>{[...task.completeness.missing_fields, ...task.completeness.conflicts].map((issue) => <li key={`${issue.reason}:${issue.field}`}><strong>{issue.label}</strong> · {reasons[issue.reason] || issue.reason}{issue.source ? ` · 来源：${issue.source}` : ""}</li>)}</ul>
      <Space wrap><span>负责人：{task.assignee?.display_name || "未认领"}</span><Button disabled={!!busy || task.assignee?.id === user?.id} loading={busy === task.pn_id} onClick={() => void assign(task, user!.id)}>我来处理</Button><Select aria-label={`分派 ${task.pn_display}`} allowClear placeholder="分派给员工" style={{ width: 150 }} disabled={!!busy} value={task.assignee?.id} onChange={(value) => void assign(task, value ?? null)} options={people.map((person) => ({ value: person.id, label: person.display_name }))} /><Link to={`/pn/${encodeURIComponent(task.pn_id)}`}>核对并编辑资料</Link></Space>
    </Card>)}
    <Pagination current={query.page || 1} pageSize={20} total={total} showSizeChanger={false} onChange={(page) => setQuery((previous) => ({ ...previous, page }))} />
  </section>;
}
