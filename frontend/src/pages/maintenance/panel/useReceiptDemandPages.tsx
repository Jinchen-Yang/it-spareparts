import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Button } from "antd";
import { getReturnReceiptDemands } from "../../../api/maintenanceOperations";
import { readError } from "./panelUtils";
import { isPanelAccessError, usePanelOwner } from "./panelAccess";
import { availableReceiptDemand, receiptDemandOption } from "./returnReceiptCapacity";

type Option = ReturnType<typeof receiptDemandOption>;
type EditContext = { receipt_id?: string; transfer_from_project_id?: string };
interface DemandPage {
  project: string;
  edit: EditContext;
  q?: string;
  page: number;
  loaded: number;
  total?: number;
  draftId?: string | null;
}

/** 仅在登记弹窗中分页读取。编辑时服务端会把原关联排在第一页。 */
export function useReceiptDemandPages(
  onAccessDenied: (project?: string, error?: unknown) => void,
  selectedId: () => string | null | undefined,
  onPageReset?: () => void,
) {
  const lazy = import.meta.env.VITE_MAINTENANCE_LAZY_RECEIPTS !== "false";
  const [progress, setProgress] = useState("");
  const scanLabels = useRef(false);
  const resetOnOpen = useRef(false);
  const [options, setOptions] = useState<Option[]>([]);
  const [loading, setLoading] = useState(false);
  const [denied, setDenied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [more, setMore] = useState<DemandPage | null>(null);
  const activePage = useRef<DemandPage | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>();
  // 搜索或翻页后，已选项仍需按稳定身份校验容量。只在同一次弹窗、同一项目内复用。
  const cache = useRef(new Map<string, Option>());
  // 翻页在途时仍可更换选择，重新核对时只取当前选中的稳定身份。
  const getSelected = useRef(selectedId);
  getSelected.current = selectedId;

  const cancel = useCallback(() => {
    clearTimeout(timer.current);
    activePage.current = null;
    scanLabels.current = false;
    resetOnOpen.current = false;
    cache.current.clear();
  }, []);
  useEffect(() => cancel, [cancel]);

  const { checkOwner, sessionChanged } = usePanelOwner(useCallback(() => {
    cancel();
    onAccessDenied();
  }, [cancel, onAccessDenied]));

  // 失去项目访问权时，已读页、PN 建议与选中项容量必须同时失效。重新授权后从首页重读。
  const rejectAccess = useCallback((err: unknown) => {
    const current = activePage.current;
    if (!current || !isPanelAccessError(err)) return false;
    cancel();
    onAccessDenied(current.project, err);
    activePage.current = { project: current.project, edit: current.edit, draftId: getSelected.current(), loaded: 0, page: 1 };
    setOptions([]);
    setMore(null);
    setLoading(false);
    setDenied(true);
    setProgress("");
    setError(readError(err, "需求单候选不可用，请重新加载"));
    return true;
  }, [cancel, onAccessDenied]);

  const request = useCallback(async (target: DemandPage) => {
    if (!checkOwner()) return;
    activePage.current = target;
    resetOnOpen.current = false;
    setLoading(true);
    setError(null);
    setMore(null);
    try {
      let restarted = false;
      for (;;) {
        const { project, edit, q, page } = target;
        const { data } = await getReturnReceiptDemands(project, {
          page, page_size: 100, ...(q ? { q } : {}), ...edit,
        });
        if (activePage.current !== target || !checkOwner()) return;
        const rows = data.rows ?? [];
        const loaded = target.loaded + rows.length;
        // 其他人填满或释放额度会移动分页边界，即使空尾页恰好凑满新总数也不能接到旧页后。
        if (page > 1 && (data.total !== target.total || !rows.length || loaded > data.total)) {
          cache.current.clear();
          onPageReset?.();
          setOptions([]);
          setProgress("");
          target = { project, edit, q, page: 1, loaded: 0, draftId: getSelected.current() };
          activePage.current = target;
          if (restarted) throw new Error("需求单列表持续变化，请重新加载");
          restarted = true;
          continue;
        }
        if ((data.page != null && data.page !== page) || !Number.isSafeInteger(data.total)
          || loaded > data.total || (!rows.length && loaded < data.total)) {
          throw new Error("需求单分页不完整，请重新加载");
        }
        const next = rows.filter(availableReceiptDemand).map(receiptDemandOption);
        // 草稿重开或分页重置时，所选可能在后页；按稳定 ID 独立复核。
        if (page === 1 && target.draftId && !next.some((item) => item.value === target.draftId)) {
          // 服务端按完整 ID 优先排序，但同项目编辑还会将原关联置顶。第二条才可能是换选单。
          const pageSize = edit.receipt_id && !edit.transfer_from_project_id ? 2 : 1;
          const selected = await getReturnReceiptDemands(project, { q: target.draftId, page: 1, page_size: pageSize, ...edit });
          if (activePage.current !== target || !checkOwner()) return;
          const row = selected.data.rows.find((item) => item.source_order_id === target.draftId);
          if (row && availableReceiptDemand(row)) next.unshift(receiptDemandOption(row));
        }
        setDenied(false);
        next.forEach((option) => cache.current.set(option.value, option));
        setOptions((previous) => {
          if (page === 1) return next;
          const merged = new Map(previous.map((item) => [item.value, item]));
          next.forEach((item) => merged.set(item.value, item));
          return [...merged.values()];
        });
        setProgress(`已加载 ${loaded} / ${data.total} 张需求单`);
        if (loaded >= data.total) break;
        const following = { ...target, loaded, total: data.total, page: page + 1 };
        if (lazy && !scanLabels.current) {
          setMore(following);
          break;
        }
        target = following;
        activePage.current = target;
      }
    } catch (err) {
      if (activePage.current === target && checkOwner() && !rejectAccess(err)) setError(readError(err, "需求单候选加载失败，请重试"));
    } finally {
      if (activePage.current === target) setLoading(false);
    }
  }, [lazy, rejectAccess, checkOwner, onPageReset]);

  const start = useCallback((project: string, edit: EditContext = {}, draftId?: string | null) => {
    cancel();
    setDenied(false);
    setProgress("");
    setOptions([]);
    void request({ project, edit, page: 1, loaded: 0, draftId });
  }, [cancel, request]);
  const retry = () => {
    const current = activePage.current;
    if (current) void request(resetOnOpen.current
      ? { project: current.project, edit: current.edit, page: 1, loaded: 0 }
      : { ...current });
  };
  // 批量草稿原本按完整展示标签在本地检索（含日期、额度），不能用单号/PN 接口替代。
  // 有检索意图才续读剩余页；清空或关闭下拉后不再继续发请求。
  const searchLabels = (text: string) => {
    scanLabels.current = !!text.trim();
    if (scanLabels.current && more && !loading) void request(more);
  };
  const search = (text: string) => {
    // 收起时 Select 还会派发一次空搜索。等下次展开再恢复首页。
    if (denied || !activePage.current || (resetOnOpen.current && !text)) return;
    const { project, edit } = activePage.current;
    // 输入时就使旧响应失效，不等防抖窗口结束。
    resetOnOpen.current = false;
    activePage.current = { project, edit, q: text.trim(), page: 1, loaded: 0 };
    clearTimeout(timer.current);
    setOptions([]);
    setProgress("");
    setMore(null);
    setError(null);
    setLoading(true);
    timer.current = setTimeout(() => {
      if (activePage.current) void request(activePage.current);
    }, 300);
  };
  const onOpenChange = (open: boolean) => {
    if (!open) {
      scanLabels.current = false;
      resetOnOpen.current = !!activePage.current?.q;
      if (resetOnOpen.current) {
        clearTimeout(timer.current);
        setLoading(false);
      }
    } else if (resetOnOpen.current && activePage.current) {
      // 单选下拉关闭后搜索框会清空。下次展开才回到首页，不打断已选项的容量校验。
      clearTimeout(timer.current);
      setOptions([]);
      setProgress("");
      const { project, edit } = activePage.current;
      void request({ project, edit, page: 1, loaded: 0 });
    }
  };
  const popupRender = (menu: ReactNode) => (
    <>
      {menu}
      {loading && <div role="status" style={{ padding: 8 }}>{progress || "正在加载需求单…"}</div>}
      {more && (
        <Button type="link" block onMouseDown={(event) => event.preventDefault()}
          onClick={() => { void request(more); }}>
          加载更多需求单
        </Button>
      )}
    </>
  );
  return { lazy, sessionChanged, checkOwner, denied, rejectAccess, options, cache, start, cancel, retry, error, loading, search, searchLabels, onOpenChange, popupRender };
}
