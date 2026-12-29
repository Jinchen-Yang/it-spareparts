import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { App } from "antd";
import type { BoardOrderIdentity, BoardOrderRow, BoardOrders } from "../../../api/maintenanceBossBoard";
import { getBoardProjectOrders } from "../../../api/maintenanceBossBoard";
import { listProjectPartsRows } from "../../../api/maintenanceWorkbooks";
import type { ProjectPartsRow } from "../../../api/maintenanceWorkbooks";
import { serializeRowFilters } from "../../../api/maintenanceRowFilters";
import type { MaintenanceRowFilter } from "../../../api/maintenanceRowFilters";
import { isPanelAccessError } from "./panelAccess";
import { type PanelRefresh, type RegisterPanelRefresh, readError, useLatestRead } from "./panelUtils";

/** PN 明细服务端分页页长（后端上限 200）。 */
export const LINES_PAGE_SIZE = 20;
/** 需求单表与服务端使用相同页长，只加载当前页。 */
export const ORDERS_PAGE_SIZE = 10;

/** 兼容旧版按 200 张分批读取，关闭服务端分页时交给表格在本地翻页。 */
async function readAllOrders(
  projectId: string,
  contract: string | undefined,
  isCurrent: () => boolean,
): Promise<BoardOrders | null> {
  const rows: BoardOrderRow[] = [];
  for (let page = 1; ; page += 1) {
    const { data } = await getBoardProjectOrders(projectId, {
      page, page_size: 200, contract_no: contract,
    });
    if (!isCurrent()) return null;
    rows.push(...data.rows);
    if (rows.length >= data.total) return { ...data, rows };
    if (!data.rows.length) throw new Error("需求单分页不完整");
  }
}

/**
 * 点选的需求单。PN 明细、核对导出和采购段均按稳定原单 ID 过滤。
 * 点击时拍快照，而不是每次从列表里 find——需求单重载失败或该单已不在列表时，
 * 两段的范围不能悄悄漂移成「全部」。
 */
export type SelectedOrder = BoardOrderIdentity;
type OrderRead = "scope" | "page" | "refresh";

export function useProjectOrders(projectId: string, registerRefresh: RegisterPanelRefresh) {
  const { message } = App.useApp();
  const pagedOrders = import.meta.env.VITE_MAINTENANCE_PAGED_ORDERS !== "false";
  const [orders, setOrders] = useState<BoardOrderRow[]>([]);
  const [ordersTotal, setOrdersTotal] = useState(0);
  const [ordersLoading, setOrdersLoading] = useState(false);
  const [ordersError, setOrdersError] = useState<{ page: number; reason: OrderRead; message: string } | null>(null);
  const [ordersPage, setPage] = useState(1);
  // 新增成功会在 React 提交新页码前同步触发父级读回，后者须读取重置后的页码。
  const ordersPageRef = useRef(1);
  const setOrdersPage = useCallback((page: number) => {
    ordersPageRef.current = page;
    setPage(page);
  }, []);
  const [contractFilter, setContractFilter] = useState<string | undefined>();
  // v1.36 Phase E：页面直建手工需求行（action_maintenance_demand_manage）
  const [creatingLine, setCreatingLine] = useState(false);
  const [creatingBatch, setCreatingBatch] = useState(false);
  /** 点选的需求单＝行过滤（再点一次取消）；默认展示项目全部备件行。 */
  const [selectedOrder, setSelectedOrder] = useState<SelectedOrder | null>(null);
  const selectedRef = useRef<SelectedOrder | null>(null);
  const [lines, setLines] = useState<ProjectPartsRow[]>([]);
  const [linesTotal, setLinesTotal] = useState<number | null>(null);
  const [linesPage, setLinesPage] = useState(1);
  const [linesLoading, setLinesLoading] = useState(false);
  const [lineFilters, setLineFilters] = useState<MaintenanceRowFilter[]>([]);
  const [linesError, setLinesError] = useState<string | null>(null);
  const filtersParam = serializeRowFilters(lineFilters);
  const rowQuery = useMemo(() => ({
    ...(filtersParam ? { filters: filtersParam } : {}),
    ...(selectedOrder ? { source_order_id: selectedOrder.source_order_id } : {}),
    ...(selectedOrder?.order_no ? { order_no: selectedOrder.order_no } : {}),
    ...(contractFilter ? { contract_no: contractFilter } : {}),
  }), [filtersParam, selectedOrder, contractFilter]);
  const readOrders = useLatestRead();
  const readLines = useLatestRead();
  const accessEpoch = useRef(0);
  const [scopeRequired, setScopeRequired] = useState(false);
  /** 采购段自己的读回函数（由 ProjectProcurementPanel 登记），一起进落库后的读回屏障。 */
  const procurementRefresh = useRef<PanelRefresh | null>(null);
  const registerProcurementRefresh = useCallback((refresh: PanelRefresh | null) => {
    procurementRefresh.current = refresh;
  }, []);

  /** 选中/取消一张需求单：范围一换，PN 明细回第一页。 */
  const selectOrder = useCallback((next: SelectedOrder | null) => {
    selectedRef.current = next;
    setSelectedOrder(next);
    setLinesPage(1);
  }, []);

  // 撤权使三段及导出同时失效。单独重试只重读需求单，等待用户明确选择查看范围。
  const rejectAccess = useCallback((err: unknown, page = ordersPageRef.current) => {
    if (!isPanelAccessError(err)) return false;
    accessEpoch.current += 1;
    setScopeRequired(true);
    selectOrder(null);
    setOrders([]);
    setOrdersTotal(0);
    setOrdersLoading(false);
    setOrdersError({ page, reason: "scope", message: readError(err, "项目访问失效，请重新加载需求单") });
    setLineFilters([]);
    setLines([]);
    setLinesTotal(null);
    setLinesError(null);
    setLinesLoading(false);
    setCreatingLine(false);
    setCreatingBatch(false);
    return true;
  }, [selectOrder]);

  // 03 工作簿三个接口均复核项目访问权。业务错误仍交给工作簿处理，包括冲突草稿重试。
  const runWorkbookRequest = async <T,>(request: () => Promise<T>) => {
    const epoch = accessEpoch.current;
    const token = localStorage.getItem("token");
    try {
      return await request();
    } catch (err) {
      if (epoch === accessEpoch.current && token === localStorage.getItem("token")) rejectAccess(err);
      throw err;
    }
  };

  const loadOrders = useCallback((page = 1, reason: OrderRead = "scope") => readOrders(async (latest) => {
    const epoch = accessEpoch.current;
    const isCurrent = () => latest() && epoch === accessEpoch.current;
    setOrdersLoading(true);
    setOrdersError(null);
    if (reason === "scope") {
      setOrders([]);
      setOrdersTotal(0);
    }
    try {
      const selected = selectedRef.current;
      const fetchPage = async (page: number) => {
        const { data } = await getBoardProjectOrders(projectId, {
          page, page_size: ORDERS_PAGE_SIZE, contract_no: contractFilter,
          ...(selected ? { selected_source_order_id: selected.source_order_id } : {}),
        });
        if ((data.page != null && data.page !== page) || !Number.isSafeInteger(data.total) || data.total < data.rows.length
          || (data.selected_order && data.selected_order.source_order_id !== selected?.source_order_id)) {
          throw new Error("需求单分页不完整");
        }
        return data;
      };
      let data = pagedOrders
        ? await fetchPage(page)
        : await readAllOrders(projectId, contractFilter, isCurrent);
      if (!isCurrent() || !data) return false;
      // 作废或改派后末页可能消失。只补读一次，连续变动时保留重试入口。
      const lastPage = Math.max(1, Math.ceil(data.total / ORDERS_PAGE_SIZE));
      if (pagedOrders && page > lastPage && data.total > 0) {
        data = await fetchPage(lastPage);
        if (!isCurrent()) return false;
      }
      if (data.total && !data.rows.length) throw new Error("需求单分页不完整");
      // 老服务没有跨页复核字段。普通翻页不能把“不在本页”当作已改派。
      // 仅落库后选中单在本页之外时，沿用旧查询复核完整范围。
      let current = data.selected_order;
      if (selected && current === undefined) {
        current = data.rows.find((order) => order.source_order_id === selected.source_order_id);
        if (!current && data.rows.length === data.total) current = null;
        if (current === undefined && reason === "refresh") {
          const all = await readAllOrders(projectId, contractFilter, isCurrent);
          if (!isCurrent() || !all) return false;
          current = all.rows.find((order) => order.source_order_id === selected.source_order_id) ?? null;
        }
      }
      setOrdersPage(data.total ? Math.min(page, lastPage) : 1);
      setOrders(data.rows);
      setOrdersTotal(data.total);
      // 成功复核后才取消过滤，读取失败时保留原来的 PN 明细和采购范围。
      if (selected && selectedRef.current === selected) {
        if (current === null) {
          selectOrder(null);
          message.info(`需求单 ${selected.order_no} 已不在当前列表，已取消按单过滤`);
        } else if (current && (current.order_no !== selected.order_no
          || current.duplicate_order_no !== selected.duplicate_order_no)) {
          selectOrder({
            order_no: current.order_no, source_order_id: current.source_order_id,
            duplicate_order_no: current.duplicate_order_no,
          });
        }
      }
      return true;
    } catch (err) {
      if (isCurrent() && !rejectAccess(err, page)) {
        // 普通翻页失败时仍停在原页。范围已变或落库后不能沿用旧快照。
        if (reason !== "page") {
          setOrders([]);
          setOrdersTotal(0);
        }
        setOrdersError({ page, reason, message: readError(err, "需求单加载失败") });
      }
      return false;
    } finally {
      if (isCurrent()) setOrdersLoading(false);
    }
  }), [projectId, contractFilter, pagedOrders, readOrders, selectOrder, setOrdersPage, rejectAccess]);

  const loadLines = useCallback(() => readLines(async (latest) => {
    if (scopeRequired) return false;
    const epoch = accessEpoch.current;
    const isCurrent = () => latest() && epoch === accessEpoch.current;
    setLinesLoading(true);
    setLinesTotal(null);
    setLinesError(null);
    try {
      const params = { page_size: LINES_PAGE_SIZE, ...rowQuery };
      let page = linesPage;
      let resp = await listProjectPartsRows(projectId, { page, ...params });
      if (!isCurrent()) return false;
      // 落库后总数收缩（改派 / 作废）时停留的页码可能已越界：服务端回空页但 total>0。
      // 夹到最后一页重读并同步页码，否则受控表格停在一张空白页（工单 319）。
      const lastPage = Math.max(1, Math.ceil(resp.total / LINES_PAGE_SIZE));
      if (!resp.rows.length && resp.total > 0 && page > lastPage) {
        page = lastPage;
        resp = await listProjectPartsRows(projectId, { page, ...params });
        if (!isCurrent()) return false;
        setLinesPage(page);
      }
      setLines(resp.rows);
      setLinesTotal(resp.total);
      return true;
    } catch (err) {
      if (isCurrent() && !rejectAccess(err)) {
        setLines([]);
        setLinesTotal(null);
        setLinesError(readError(err, "备件明细加载失败"));
      }
      return false;
    } finally {
      if (isCurrent()) setLinesLoading(false);
    }
  }), [projectId, rowQuery, linesPage, readLines, scopeRequired, rejectAccess]);

  useEffect(() => { void loadOrders(); }, [loadOrders]);
  useEffect(() => { void loadLines(); }, [loadLines]);

  // 落库后的读回屏障：三段各自读回，任一没完成都算没完成。采购段也在屏障里——
  // 03 回传（will_reassign_orders → 改派需求单）与概览挂靠都会改需求单归属，
  // 而归属正是采购链唯一的输入。
  const refreshAll = useCallback(async () => {
    if (scopeRequired) return false;
    const [ordersOk, linesOk, procurementOk] = await Promise.all([
      loadOrders(ordersPageRef.current, "refresh"),
      loadLines(),
      procurementRefresh.current?.() ?? Promise.resolve(true),
    ]);
    return ordersOk && linesOk && procurementOk;
  }, [loadOrders, loadLines, scopeRequired]);

  useEffect(() => {
    registerRefresh("parts-orders", refreshAll);
    return () => { registerRefresh("parts-orders", null); };
  }, [refreshAll, registerRefresh]);

  /** 合同一换，原选中的需求单多半已不在列表里：清选中、两张表都回第一页，三段一起换范围。 */
  const onContractChange = (value: string | undefined) => {
    setContractFilter(value);
    selectOrder(null);
    setOrdersPage(1);
  };

  const toggleOrder = (order: BoardOrderRow) => {
    setScopeRequired(false);
    selectOrder(selectedRef.current?.source_order_id === order.source_order_id
      ? null
      : { order_no: order.order_no, source_order_id: order.source_order_id, duplicate_order_no: order.duplicate_order_no });
  };

  const changeOrdersPage = (page: number) => {
    if (pagedOrders) void loadOrders(page, "page");
    else setOrdersPage(page);
  };
  const retryOrders = () => {
    if (ordersError) void loadOrders(ordersError.page, ordersError.reason);
  };
  const applyFilters = (filters: MaintenanceRowFilter[]) => {
    setLineFilters(filters);
    setLinesPage(1);
  };
  return {
    orders, ordersTotal, ordersLoading, ordersError, ordersPage, changeOrdersPage, retryOrders,
    selectedOrder, toggleOrder, contractFilter, onContractChange,
    lines, linesTotal, linesLoading, linesError, linesPage, setLinesPage, rowQuery, applyFilters, loadLines,
    scopeRequired, setScopeRequired, rejectAccess, registerProcurementRefresh, runWorkbookRequest,
    creatingLine, setCreatingLine, creatingBatch, setCreatingBatch,
  };
}
