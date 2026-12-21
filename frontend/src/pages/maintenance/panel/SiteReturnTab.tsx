import { formatBusinessDateTime } from "../../../utils/date";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { App, Alert, Button, Descriptions, Input, Modal, Space, Table, Tag, Typography } from "antd";
import type {
  SiteIssueDocument,
  SiteIssueDemandComparison,
  SiteIssueLine,
  MaintenanceCategoryFilterInput,
} from "../../../api/maintenanceOperations";
import {
  searchSiteIssues,
  voidSiteIssue,
} from "../../../api/maintenanceOperations";
import {
  SHEETS,
  applyProjectMaster,
  downloadProjectMaster,
  validateProjectMaster,
} from "../../../api/maintenanceWorkbooks";
import SiteIssueWorkflowPanel from "../../../components/maintenance/SiteIssueWorkflowPanel";
import SiteIssueAddress from "../../../components/maintenance/SiteIssueAddress";
import MaintenanceCategoryFilter from "../../../components/maintenance/MaintenanceCategoryFilter";
import WorkbookRoundTrip from "../../../components/maintenance/WorkbookRoundTrip";
import PanelActionBar from "./PanelActionBar";
import ReturnReceiptsSection from "./ReturnReceiptsSection";
import SiteIssueReturnBatch from "./SiteIssueReturnBatch";
import SiteIssueEditDrawer, { canEditSiteIssueLine } from "./SiteIssueEditDrawer";
import SiteIssueDeliveryDialog, { type DeliveryReview } from "./SiteIssueDeliveryDialog";
import { readPermissionMap } from "../../../nav";
import {
  ISSUE_STATUS,
  type RegisterPanelRefresh,
  raw,
  readError,
} from "./panelUtils";

function idempotencyKey(): string {
  const suffix = typeof globalThis.crypto?.randomUUID === "function"
    ? globalThis.crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `site-void-${suffix}`;
}

const DEMAND_COMPARISON_REASON: Record<Exclude<SiteIssueDemandComparison["status"], "matched" | "not_actual">, string> = {
  missing_order_reference: "缺少可验证的原需求单头或单号",
  ambiguous_order_reference: "历史关联未确认或需求单号不唯一，请重选需求单",
  demand_not_found: "本项目需求单或关联明细缺失，或无法确认归属",
  conflicting_reference: "需求单头、单号或明细型号存在冲突",
  group_has_unresolved_issues: "同组有领用关联待确认，已领数量不完整，暂不计算差量",
  order_voided: "需求单已作废或取消",
  line_voided: "该型号的需求明细均已作废",
  part_not_found: "该需求单没有此型号的需求明细",
  demand_not_effective: "需求单未生效",
  invalid_demand_quantity: "需求数量缺失或无效",
};

function DemandComparison({ comparison }: { comparison?: SiteIssueDemandComparison }) {
  if (!comparison || comparison.status === "not_actual") return <span>—</span>;
  const { status, match_basis, demand_order_no, demand_quantity, issued_quantity, difference } = comparison;
  const hasQuantities = issued_quantity !== null;
  return <Space direction="vertical" size={0}>
    {demand_order_no ? <span>{demand_order_no}</span> : null}
    {hasQuantities ? <>
      <Typography.Text type="secondary">
        同单同型号汇总{match_basis === "wbdd_line" ? " · 已校验原始明细" : " · 按需求单关联"}
      </Typography.Text>
      <span>
        {status !== "group_has_unresolved_issues" && <>最新需求 {raw(demand_quantity)} · </>}
        已关联累计已领 {issued_quantity}
      </span>
      {status === "matched" && difference !== null ? <Typography.Text type={difference.startsWith("-") ? "danger" : undefined}>
        差量 {difference}{difference.startsWith("-") ? "（超领）" : ""}
      </Typography.Text> : null}
    </> : null}
    {status !== "matched" ? <Typography.Text type="warning">
      待核对：{DEMAND_COMPARISON_REASON[status]}
    </Typography.Text> : null}
  </Space>;
}

interface SiteReturnRow {
  issueLineId: string;
  issue: SiteIssueDocument;
  /**
   * null = 整单作废后的摘要行：面板作废把明细一并软作废、search 只回活行，
   * 没有这一行用户就无从核对「作废成功了没有」。
   */
  line: SiteIssueLine | null;
}

async function fetchAllRows<T>(
  loadPage: (page: number) => Promise<{ data: { rows: T[]; total: number } }>,
  isCurrent: () => boolean,
): Promise<T[]> {
  const rows: T[] = [];
  let page = 1;
  let total = 0;
  do {
    const response = await loadPage(page);
    if (!isCurrent()) return [];
    total = response.data.total;
    const nextRows = response.data.rows;
    if (!nextRows.length) break;
    rows.push(...nextRows);
    page += 1;
  } while (rows.length < total);
  return rows;
}

function returnRequirement(row: SiteReturnRow): { label: string; color: string } {
  if (row.issue.workflow_status === "void" || !row.line) return { label: "领用已作废", color: "default" };
  const line = row.line;
  const state = line.return_requirement?.requirement_status;
  if (state) {
    // Native issue requirements may preserve a server-owned category snapshot.
    // Current editable flags describe input intent and cannot override that result.
    const label = state === "required" ? "应返" : state === "exempt" ? "免返" : "待确认品类";
    return {
      label: line.no_return == null ? `按规则判断（${label}）` : label,
      color: state === "required" ? "orange" : state === "exempt" ? "blue" : "gold",
    };
  }
  if (line.no_return === true) return { label: "免返", color: "blue" };
  if (line.no_return === false) return { label: "应返", color: "orange" };
  return { label: "按规则判断（待确认品类）", color: "gold" };
}

/** 领用事实与收到返件分别展示；返件总数仅由项目/需求单台账汇总。 */
export function SiteReturnTab({
  projectId,
  exportBase,
  canUpload,
  onChanged,
  registerRefresh,
  focusIssueLineId,
  focusReceiptId,
  onClearFocus,
}: {
  projectId: string;
  exportBase: string;
  canUpload: boolean;
  onChanged: () => Promise<boolean>;
  registerRefresh: RegisterPanelRefresh;
  focusIssueLineId?: string;
  focusReceiptId?: string;
  onClearFocus?: () => void;
}) {
  const { message } = App.useApp();
  const [rows, setRows] = useState<SiteReturnRow[]>([]);
  const [linesPage, setLinesPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selectedLineIds, setSelectedLineIds] = useState<React.Key[]>([]);
  const [editTarget, setEditTarget] = useState<SiteReturnRow | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [editingPending, setEditingPending] = useState(false);
  const [review, setReview] = useState<DeliveryReview | null>(null);
  const issueSection = useRef<HTMLElement>(null);
  const receiptSection = useRef<HTMLElement>(null);
  const requestSeq = useRef(0);
  const [categoryFilter, setCategoryFilter] = useState<MaintenanceCategoryFilterInput>({});
  const categoryFilterRef = useRef<MaintenanceCategoryFilterInput>({});

  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    setLoading(true);
    const appliedFilter = focusIssueLineId ? { issue_line_id: focusIssueLineId } : categoryFilterRef.current;
    try {
      setLoadError(null);
      const issues = await fetchAllRows<SiteIssueDocument>((page) => searchSiteIssues({
        project_id: projectId, page, page_size: 100, ...appliedFilter,
      }), () => seq === requestSeq.current);
      if (seq !== requestSeq.current) return false;
      setSelectedLineIds([]);
      setRows(issues.flatMap((issue): SiteReturnRow[] => {
        if (issue.workflow_status === "void" && !issue.lines.length) {
          // 整单作废后没有活行：给一行摘要（单号/日期/作废时间），不参与任何合计
          return [{
            issueLineId: `void:${issue.issue_id}`,
            issue,
            line: null,
          }];
        }
        return issue.lines.map((line) => {
          return {
            issueLineId: line.issue_line_id,
            issue,
            line,
          };
        });
      }));
      return true;
    } catch (err) {
      if (seq === requestSeq.current) {
        setRows([]);
        setLoadError(readError(err, "领用记录加载失败，不代表没有领用记录"));
      }
      return false;
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [projectId, focusIssueLineId]);

  useEffect(() => {
    const section = focusIssueLineId ? issueSection : focusReceiptId ? receiptSection : null;
    section?.current?.scrollIntoView?.({ block: "start" });
  }, [projectId, focusIssueLineId, focusReceiptId]);

  useEffect(() => {
    categoryFilterRef.current = {};
    setCategoryFilter({});
    setLinesPage(1);
    setSelectedLineIds([]);
    setRows([]);
    setReview(null);
    setVoidTarget(null);
    setEditTarget(null);
    setEditOpen(false);
    setEditingPending(false);
    registerRefresh("site", load);
    void load();
    return () => {
      requestSeq.current += 1;
      registerRefresh("site", null);
    };
  }, [load, registerRefresh]);

  // 2026-08-23：做错的领用单可整单作废（软作废，历史与审计保留）。
  // 门禁与后端一致：site_issue_manage 动作 + 成本可见（页面权限天然具备）。
  const perms = readPermissionMap();
  const canManageIssues = !!perms.action_maintenance_site_issue_manage
    && !!perms.data_purchase_cost;
  const canVoidIssues = canManageIssues;
  const canResolveCategory = localStorage.getItem("role") === "admin";
  const canCorrectLine = (row: SiteReturnRow) => !!row.line
    && row.issue.project_id === projectId
    && canEditSiteIssueLine(row.issue, row.line);
  const selectedLines = rows.filter((row) => selectedLineIds.includes(row.issueLineId) && canCorrectLine(row))
    .map((row) => ({
      issueId: row.issue.issue_id, issueNo: row.issue.display_no || row.issue.issue_no,
      issueVersion: row.issue.version, lineId: row.line!.issue_line_id,
      lineNo: row.line!.line_no, lineVersion: row.line!.version,
      pn: row.line!.pn, noReturn: row.line!.no_return,
    }));
  const [voidTarget, setVoidTarget] = useState<SiteIssueDocument | null>(null);
  const [voidReason, setVoidReason] = useState("");
  const [voiding, setVoiding] = useState(false);
  const voidAttempt = useRef<{ content: string; key: string } | null>(null);
  // 2026-08-23 体验修正：作废是整单语义，同单每一行都给按钮（用户看到
  // 空白列会以为该单不能作废）；弹窗里写清该单共几行一起作废
  const linesPerIssue = useMemo(() => {
    const counts = new Map<string, number>();
    for (const row of rows) {
      if (!row.line) continue; // 已作废摘要行不是明细，不计入
      counts.set(row.issue.issue_id, (counts.get(row.issue.issue_id) ?? 0) + 1);
    }
    return counts;
  }, [rows]);

  const confirmVoid = async () => {
    if (!voidTarget || !voidReason.trim()) return;
    setVoiding(true);
    const content = JSON.stringify([voidTarget.issue_id, voidTarget.version, voidReason.trim()]);
    if (voidAttempt.current?.content !== content) voidAttempt.current = { content, key: idempotencyKey() };
    try {
      await voidSiteIssue(voidTarget.issue_id, {
        project_id: voidTarget.project_id,
        version: voidTarget.version,
        idempotency_key: voidAttempt.current.key,
        reason: voidReason.trim(),
      });
      const issueNo = voidTarget.display_no || voidTarget.issue_no;
      setVoidTarget(null);
      setVoidReason("");
      if (await onChanged()) {
        message.success(`领用单 ${issueNo} 已作废并刷新`);
      } else {
        message.warning(`领用单 ${issueNo} 已作废，但页面刷新失败；旧数据已失效，请重试。`);
      }
    } catch (err) {
      message.error(readError(err, "作废失败，请刷新后重试"));
    } finally {
      setVoiding(false);
    }
  };

  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <section ref={receiptSection} aria-labelledby="return-receipts-heading">
        <Space direction="vertical" size={8} style={{ width: "100%" }}>
          <Typography.Title id="return-receipts-heading" level={4} style={{ margin: 0 }}>
            返还登记与台账
          </Typography.Title>
          <ReturnReceiptsSection
            key={`receipts-${projectId}`}
            focusReceiptId={focusReceiptId}
            onClearFocus={onClearFocus}
            projectId={projectId}
            onChanged={onChanged}
            registerRefresh={registerRefresh}
          />
        </Space>
      </section>

      <section aria-labelledby="site-issue-heading">
        <Space direction="vertical" size={8} style={{ width: "100%" }}>
          <Typography.Title id="site-issue-heading" level={4} style={{ margin: "12px 0 0" }}>
            领用登记与单据
          </Typography.Title>
          {/* v1.36：复活 v1.21 的领用工作台（新增/编辑/确认，candidate 适配器门禁），
              入口与作废同门禁：site_issue_manage + 成本可见。 */}
          <SiteIssueWorkflowPanel
            key={`workflow-${projectId}`}
            projectId={projectId}
            canManage={canManageIssues}
            onChanged={onChanged}
            registerRefresh={registerRefresh}
          />
        </Space>
      </section>

      <section ref={issueSection} aria-labelledby="site-issue-details-heading">
        <Space direction="vertical" size={8} style={{ width: "100%" }}>
          <Typography.Title id="site-issue-details-heading" level={5} style={{ margin: "12px 0 0" }}>
            领用明细与批量维护
          </Typography.Title>
          <PanelActionBar
            workbook={(
              <WorkbookRoundTrip
                size="small"
                title="维保领用与返还"
                filename={`${exportBase}-${SHEETS.site}.xlsx`}
                canUpload={canUpload}
                onDownload={() => downloadProjectMaster(projectId, [SHEETS.site])}
                onValidate={(file) => validateProjectMaster(projectId, file)}
                onApply={(file, opts) => applyProjectMaster(projectId, file, opts)}
                onAfterApply={onChanged}
              />
            )}
            hint="Excel 批量维护：下载后回填领用事实、领用地址和是否应返还，再在此上传；地址留空保留原值，清空请在地址操作列填写“清空”"
          />
          {focusIssueLineId ? <Alert type="info" showIcon message="当前仅显示待核对的领用行"
            action={onClearFocus ? <Button size="small" onClick={onClearFocus}>查看全部领用</Button> : undefined} />
            : <MaintenanceCategoryFilter labelPrefix="领用" value={categoryFilter} onChange={(next) => {
            setSelectedLineIds([]);
            categoryFilterRef.current = next;
            setCategoryFilter(next);
            setLinesPage(1);
            void load();
          }} />}
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            按当前主数据库品类筛选领用明细；作废操作仍影响整张领用单。
          </Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            需求核对仅提示，不修改单据。按需求单和型号累计有效的已关联领用，不受分页或筛选影响；同组数值请勿重复相加。差量 = 最新需求 − 已关联累计已领。
          </Typography.Text>
          {canManageIssues ? <SiteIssueReturnBatch key={`return-requirement-${projectId}`}
            selection={selectedLines} disabled={loading || !!loadError || editingPending}
            onChanged={async () => { setSelectedLineIds([]); return onChanged(); }} /> : null}
          {canManageIssues && editTarget && !editOpen ? <Button onClick={() => setEditOpen(true)}>继续编辑或核对领用</Button> : null}
          {loadError ? <Alert type="error" showIcon message={loadError} action={<Button onClick={() => { void load(); }}>重新加载领用</Button>} /> : null}
          <Table<SiteReturnRow>
        rowKey="issueLineId"
        size="small"
        loading={loading}
        dataSource={rows}
        rowSelection={canManageIssues ? {
          selectedRowKeys: selectedLineIds,
          onChange: setSelectedLineIds,
          getCheckboxProps: (row) => ({
            disabled: loading || !canCorrectLine(row),
            title: canCorrectLine(row) ? "选择领用行" : "此来源或状态不支持页面更正返还要求",
          }),
        } : undefined}
        scroll={{ x: 1560 }}
        expandable={{
          rowExpandable: (row) => !!row.line,
          expandedRowRender: (row) => <Descriptions size="small" column={{ xs: 1, sm: 2, md: 3 }}>
            <Descriptions.Item label="描述来源">当前型号主数据</Descriptions.Item>
            <Descriptions.Item label="品牌">{raw(row.line?.brand)}</Descriptions.Item>
            <Descriptions.Item label="品类">{[row.line?.category_major, row.line?.category_minor].filter(Boolean).join(" / ") || "—"}</Descriptions.Item>
            <Descriptions.Item label="单位">{raw(row.line?.unit)}</Descriptions.Item>
            <Descriptions.Item label="领用人">{raw(row.issue.receiver)}</Descriptions.Item>
            <Descriptions.Item label="发出人">{raw(row.issue.issued_by)}</Descriptions.Item>
            <Descriptions.Item label="领用地址（现场位置）"><SiteIssueAddress value={row.issue.site_location} showLabel={false} /></Descriptions.Item>
            <Descriptions.Item label="关联需求单">{raw(row.line?.demand_order_no ?? row.line?.source_order_id)}</Descriptions.Item>
            <Descriptions.Item label="来源明细">{raw(row.line?.source_line_id)}</Descriptions.Item>
          </Descriptions>,
        }}
        pagination={{ current: linesPage, onChange: setLinesPage, pageSize: 10, showSizeChanger: false }}
        locale={{ emptyText: loadError ? "领用记录读取失败，请重新加载" : focusIssueLineId ? "未找到该领用行，请刷新核对" : "本项目暂无维保领用记录" }}
        columns={[
          { title: "领用单号", render: (_value, item) => raw(item.issue.display_no || item.issue.issue_no) },
          { title: "领用日期", render: (_value, item) => raw(item.issue.issue_date) },
          { title: "领用地址", width: 220, render: (_value, item) => <SiteIssueAddress value={item.issue.site_location} showLabel={false} /> },
          {
            title: "领用状态",
            render: (_value, item) => {
              const status = ISSUE_STATUS[item.issue.workflow_status];
              const voidedAt = item.line || !item.issue.voided_at ? null : formatBusinessDateTime(item.issue.voided_at);
              return (
                <Space direction="vertical" size={0}>
                  <Tag color={status?.color}>{status?.label ?? item.issue.workflow_status}</Tag>
                  {voidedAt ? (
                    <span style={{ fontSize: 12, color: "rgba(0,0,0,.45)" }}>
                      作废于 {voidedAt}
                    </span>
                  ) : null}
                </Space>
              );
            },
          },
          { title: "PN / 当前型号描述", width: 220, render: (_value, item) => <Space direction="vertical" size={0}>
            <span style={{ fontFamily: "monospace" }}>{raw(item.line?.pn)}</span>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{raw(item.line?.description)}</Typography.Text>
          </Space> },
          { title: "SN", render: (_value, item) => raw(item.line?.serial_number) },
          { title: "领用数量", render: (_value, item) => raw(item.line?.quantity) },
          { title: "需求与领用核对", width: 240,
            render: (_value, item) => <DemandComparison comparison={item.line?.demand_comparison} /> },
          {
            title: "是否应返还",
            render: (_value, item) => {
              const status = returnRequirement(item);
              return <Space direction="vertical" size={2}>
                <Tag color={status.color}>{status.label}</Tag>
                {item.line?.obligation_mismatch && <Typography.Text type="warning">
                  冻结数量 {item.line.obligation_mismatch.source_quantity}，与领用量不一致
                </Typography.Text>}
                {(item.line?.pending_obligation || (item.line?.needs_obligation_projection && canManageIssues))
                  && item.issue.project_id === projectId && canResolveCategory
                  && item.line.delivery_line_id && item.line.return_requirement?.requirement_status === "pending_category"
                  && ["confirmed", "corrected"].includes(item.issue.workflow_status)
                  ? <Button size="small" disabled={editingPending || loading}
                    onClick={() => setReview({ action: "category", issue: item.issue, line: item.line! })}>补判品类</Button> : null}
              </Space>;
            },
          },
          { title: "现场备注", width: 200, render: (_value, item) => raw(item.line?.remark) },
          ...(canVoidIssues
            ? [{
                title: "操作",
                key: "ops",
                width: 150,
                render: (_value: unknown, item: SiteReturnRow) =>
                  item.issue.workflow_status === "void" ? (
                    <Tag>已作废</Tag>
                  ) : (
                    <Space wrap>
                    {item.line?.delivery_line_id && item.issue.project_id === projectId && canResolveCategory
                      && ["confirmed", "corrected"].includes(item.issue.workflow_status) && <>
                      <Button size="small" disabled={editingPending || loading}
                        onClick={() => setReview({ action: "link", issue: item.issue, line: item.line! })}>核对需求单</Button>
                      {item.line.obligation_mismatch && <Button size="small" disabled={editingPending || loading}
                        onClick={() => setReview({ action: "sync_quantity", issue: item.issue, line: item.line! })}>同步冻结数量</Button>}
                    </>}
                    {canCorrectLine(item) ? <Button size="small" aria-label="编辑领用行"
                      disabled={loading || editingPending}
                      onClick={() => { setEditTarget(item); setEditOpen(true); }}>编辑</Button> : null}
                    <Button
                      size="small"
                      danger
                      disabled={editingPending}
                      onClick={() => { setVoidTarget(item.issue); setVoidReason(""); }}
                    >
                      作废
                    </Button>
                    </Space>
                  ),
              }]
            : []),
        ]}
          />
        </Space>
      </section>
      {canResolveCategory && review && review.issue.project_id === projectId && <SiteIssueDeliveryDialog
        key={review.line.issue_line_id} review={review} onClose={() => setReview(null)} onChanged={onChanged} />}
      {canManageIssues && editTarget?.line ? <SiteIssueEditDrawer key={`${projectId}-${editTarget.issueLineId}`}
        issue={editTarget.issue} line={editTarget.line} open={editOpen}
        onClose={() => setEditOpen(false)} onChanged={onChanged} onPendingChange={setEditingPending} /> : null}
      <Modal
        open={voidTarget !== null}
        title={voidTarget
          ? `作废领用单 ${voidTarget.display_no || voidTarget.issue_no}（共 ${voidTarget.total_line_count ?? linesPerIssue.get(voidTarget.issue_id) ?? voidTarget.lines.length} 行）`
          : ""}
        confirmLoading={voiding}
        okText="确认作废"
        okButtonProps={{ danger: true, disabled: !voidReason.trim() }}
        cancelText="取消"
        onCancel={() => { setVoidTarget(null); setVoidReason(""); }}
        onOk={() => { void confirmVoid(); }}
      >
        <Space direction="vertical" style={{ width: "100%" }}>
          <span style={{ fontSize: 12, color: "rgba(0,0,0,.55)" }}>
            整单软作废：该单全部领用行退出成本与返还义务计算，历史与审计保留、可追溯。
          </span>
          <Input.TextArea
            value={voidReason}
            onChange={(event) => setVoidReason(event.target.value)}
            placeholder="作废原因（必填），如：录错项目 / 重复录入"
            rows={2}
            autoFocus
          />
        </Space>
      </Modal>
    </Space>
  );
}

export default SiteReturnTab;
