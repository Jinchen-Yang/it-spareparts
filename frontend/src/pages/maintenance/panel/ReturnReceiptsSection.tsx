import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Alert, Button, Space } from "antd";
import {
  type ReturnReceipt, type ReturnReceiptSummary, getReturnReceiptSummary, searchReturnReceipts,
} from "../../../api/maintenanceOperations";
import { readPermissionMap } from "../../../nav";
import { readError, type RegisterPanelRefresh } from "./panelUtils";
import { isPanelAccessError } from "./panelAccess";
import ReturnReceiptImport from "./ReturnReceiptImport";
import ReturnReceiptBatchEntry from "./ReturnReceiptBatchEntry";
import ReturnReceiptBatchMaintenance from "./ReturnReceiptBatchMaintenance";
import ReceiptWorkbookEditor from "./ReceiptWorkbookEditor";
import PanelActionBar from "./PanelActionBar";
import { ReceiptAuditDialog } from "./receipts/ReceiptAuditDialog";
import { ReceiptEditorDialog } from "./receipts/ReceiptEditorDialog";
import { ReceiptLedger, type ReceiptFilters } from "./receipts/ReceiptLedger";
import { ReceiptVoidDialog } from "./receipts/ReceiptVoidDialog";
import { useReceiptEditor } from "./receipts/useReceiptEditor";

/**
 * 返还收货台账（2026-09-11 拍板口径）：
 * 项目必选、需求单可选、PN 不限原领用、按数量统计；登记即视为已收到返件；
 * 修改/作废带版本 CAS 与审计。汇总满足恒等式 Σ(需求单) + 未关联 = 项目总量。
 */
interface ReturnReceiptsSectionProps {
  projectId: string; canImport?: boolean; onChanged?: () => Promise<boolean>;
  registerRefresh?: RegisterPanelRefresh;
  focusReceiptId?: string;
  onClearFocus?: () => void;
}

export function ReturnReceiptsSection(props: ReturnReceiptsSectionProps) {
  // 项目切换直接卸载旧台账与弹窗，避免新项目首屏等待期间沿用旧记录或旧刷新回调。
  return <ProjectReceipts key={props.projectId} {...props} />;
}

function ProjectReceipts({ projectId, canImport = true, onChanged, registerRefresh, focusReceiptId, onClearFocus }: ReturnReceiptsSectionProps) {
  const [summary, setSummary] = useState<ReturnReceiptSummary | null>(null);
  const [receipts, setReceipts] = useState<ReturnReceipt[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [includeVoided, setIncludeVoided] = useState(false);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const requestSeq = useRef(0);
  const contextSeq = useRef(0);
  const filters = useRef<ReceiptFilters>({});
  // 批量修改/作废勾选（v1.36）：只存当前页有效行；分页/项目/筛选一变即清空，不跨项目缓存
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  const perms = readPermissionMap();
  const canManage = !!perms.action_maintenance_bad_return_manage;
  // 冻结勾选快照交给批量组件；列表刷新后选中集清空，旧请求不会污染新数据
  const selectedReceipts = useMemo(
    () => receipts.filter((item) => selectedIds.includes(item.receipt_id) && item.line_status === "active"),
    [receipts, selectedIds],
  );
  const [auditTarget, setAuditTarget] = useState<ReturnReceipt | null>(null);
  const [voidTarget, setVoidTarget] = useState<ReturnReceipt | null>(null);
  const [access, setAccess] = useState<"ready" | "checking" | "denied">("ready");
  const blocked = access !== "ready";
  const invalidateProject = useCallback((checkSource: boolean) => {
    contextSeq.current += 1;
    requestSeq.current += 1;
    setAccess(checkSource ? "checking" : "denied");
    setLoading(false);
    setLoadError(null);
    setSummary(null);
    setReceipts([]);
    setTotal(0);
    setSelectedIds([]);
    setAuditTarget(null);
    setVoidTarget(null);
  }, []);
  const editor = useReceiptEditor(projectId, invalidateProject);
  const {
    checkOwner, denyProject, canContinue, restoreAccess, resetEditor, openCreate, editingContext, creating, candidates,
  } = editor;
  const load = useCallback(async (targetPage: number, withVoided: boolean) => {
    if (!checkOwner()) return false;
    const seq = ++requestSeq.current;
    setLoading(true);
    setLoadError(null);
    const onReadError = (err: unknown): never => {
      if (seq === requestSeq.current && isPanelAccessError(err)) denyProject();
      throw err;
    };
    try {
      const [summaryResult, listResult] = await Promise.all([
        getReturnReceiptSummary(projectId).catch(onReadError),
        searchReturnReceipts(projectId, {
          page: targetPage,
          page_size: 20,
          line_status: withVoided ? "all" : "active",
          ...(focusReceiptId ? { receipt_id: focusReceiptId } : {}),
          ...filters.current,
        }).catch(onReadError),
      ]);
      if (seq !== requestSeq.current || !checkOwner()) return false;
      restoreAccess();
      setAccess("ready");
      setSummary(summaryResult.data);
      setReceipts(listResult.data.items ?? []);
      setTotal(listResult.data.total ?? 0);
      return true;
    } catch (err) {
      if (seq === requestSeq.current && checkOwner()) {
        if (!canContinue() && editingContext.current) denyProject();
        setSummary(null);
        setReceipts([]);
        setTotal(0);
        setLoadError(readError(err, "返还记录加载失败；若刚刚已提交成功，请重试刷新，不要重复登记。"));
      }
      return false;
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [projectId, focusReceiptId, checkOwner, denyProject, restoreAccess, canContinue, editingContext]);

  const refresh = useCallback(() => load(page, includeVoided), [load, page, includeVoided]);
  useEffect(() => {
    if (access === "checking") void refresh();
  }, [access, refresh]);
  useEffect(() => {
    registerRefresh?.("return-receipts", refresh);
    return () => registerRefresh?.("return-receipts", null);
  }, [refresh, registerRefresh]);

  // 注册后由项目统一读回自己及兄弟区域；独立使用时仍自行刷新，不重复请求。
  const refreshAfterChange = useCallback(async () => {
    if (!canContinue()) return false;
    if (registerRefresh && onChanged) return onChanged();
    const seq = contextSeq.current;
    const loaded = await refresh();
    if (seq !== contextSeq.current) return false;
    const changed = onChanged ? await onChanged() : true;
    return loaded && changed;
  }, [refresh, registerRefresh, onChanged, canContinue]);

  // 批量收尾只清选择并进入同一读回屏障；独立挂载的跨项目守卫由 refreshAfterChange 处理。
  const refreshAfterBatch = useCallback(async () => {
    setSelectedIds([]);
    await refreshAfterChange();
  }, [refreshAfterChange]);

  useEffect(() => {
    setPage(1);
    setIncludeVoided(false);
    setAuditTarget(null);
    setVoidTarget(null);
    setSelectedIds([]);
    filters.current = {};
    const cleanup = resetEditor();
    void load(1, false);
    return () => {
      cleanup();
      contextSeq.current += 1;
      requestSeq.current += 1;
    };
  }, [load, resetEditor]);

  if (candidates.sessionChanged) {
    return <Alert type="warning" message="登录或权限已变化，请重新打开项目核对返还记录。" />;
  }
  return (
    <Space direction="vertical" size={12} style={{ width: "100%" }}>
      <PanelActionBar
        actionsFirst
        actions={canManage ? (
          <>
            {!blocked && <Button type="primary" size="small" onClick={openCreate}>登记返还</Button>}
            <ReturnReceiptBatchEntry projectId={projectId} blocked={blocked} canContinue={canContinue}
              onAccessDenied={denyProject} onDone={async () => { await refreshAfterChange(); }} />
            {!blocked && <ReceiptWorkbookEditor key={projectId} projectId={projectId} onChanged={refreshAfterChange} />}
            {selectedReceipts.length ? (
              <>
                {/* key 含 projectId：项目一换组件立即换实例，旧实例的卸载 effect 使在途批次失效 */}
                <ReturnReceiptBatchMaintenance
                  key={`update-${projectId}`}
                  mode="update"
                  onAccessDenied={denyProject}
                  canContinue={canContinue}
                  receipts={selectedReceipts}
                  onDone={() => refreshAfterBatch()}
                />
                <ReturnReceiptBatchMaintenance
                  key={`void-${projectId}`}
                  mode="void"
                  onAccessDenied={denyProject}
                  canContinue={canContinue}
                  receipts={selectedReceipts}
                  onDone={() => refreshAfterBatch()}
                />
              </>
            ) : null}
          </>
        ) : undefined}
        workbook={!blocked && canImport && canManage ? (
          <ReturnReceiptImport onApplied={refreshAfterChange} />
        ) : undefined}
        trailing={!blocked && (
          <Button
            size="small"
            type={includeVoided ? "primary" : "default"}
            onClick={() => {
              const next = !includeVoided;
              setIncludeVoided(next);
              setPage(1);
              setSelectedIds([]);
              void load(1, next);
            }}
          >
            {includeVoided ? "含已作废" : "只看有效"}
          </Button>
        )}
        hint={blocked ? undefined : "先登记现场收到的返件；批量录入或入库单导入用于一次处理多条记录。PN 不要求与领用一致"}
      />

      {access === "checking" ? (
        <Alert type="info" message="转移受限，正在重新核对原项目访问权限…" />
      ) : blocked ? (
        <Alert type="warning" message="返还记录访问受限，请重新加载核对权限。"
          description={loadError ?? (candidates.denied ? candidates.error : null)}
          action={<Button loading={loading} onClick={() => { void refresh(); }}>
            {candidates.denied && creating.current ? "重试加载需求单" : "重新加载"}
          </Button>} />
      ) : <>
        <ReceiptLedger
          key={focusReceiptId ?? ""}
          summary={summary} receipts={receipts} total={total} loading={loading}
          page={page} includeVoided={includeVoided} loadError={loadError}
          selectedIds={selectedIds} setSelectedIds={setSelectedIds}
          focusReceiptId={focusReceiptId} onClearFocus={onClearFocus}
          filters={filters.current}
          onLoad={(next, nextFilters) => {
            filters.current = nextFilters;
            setPage(next);
            setSelectedIds([]);
            void load(next, includeVoided);
          }}
          canManage={canManage} canContinue={canContinue} denyProject={denyProject}
          openEdit={editor.openEdit}
          openAudit={(row) => { if (canContinue()) setAuditTarget(row); }}
          openVoid={(row) => { if (canContinue()) setVoidTarget(row); }}
        />
        <ReceiptEditorDialog editor={editor.dialog} refresh={refresh} refreshAfterChange={refreshAfterChange} />
        {voidTarget && <ReceiptVoidDialog key={voidTarget.receipt_id} receipt={voidTarget} canContinue={canContinue}
          denyProject={denyProject} onClose={() => setVoidTarget(null)} onChanged={refreshAfterChange} />}
        {auditTarget && <ReceiptAuditDialog key={auditTarget.receipt_id} receipt={auditTarget} canContinue={canContinue}
          denyProject={denyProject} onClose={() => setAuditTarget(null)} />}
      </>}
    </Space>
  );
}

export default ReturnReceiptsSection;
