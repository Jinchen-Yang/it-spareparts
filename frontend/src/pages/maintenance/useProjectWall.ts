import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useNavigationType } from "react-router-dom";
import { useVisibleMaintenanceRefresh } from "../../utils/maintenanceRefresh";
import type { BoardProjectRow, BoardProjects, CardStatus } from "../../api/maintenanceBossBoard";
import { getBoardProjects, searchBoardProjects } from "../../api/maintenanceBossBoard";
import { boardBusinessTypeParam, type BoardBusinessTypeCode } from "../../api/maintenanceBossBoard";
import { registerSessionCacheClearer } from "../../sessionPreferences";

const PAGE_SIZE = 20;   // 一行 5 张 → 一屏 4 行；下滑续拉（#37）
// 页面位置只随本标签页的历史条目保存。返回时仍从服务器按当前权限读回。
let lastVisit: { key: string; page: number; y: number } | undefined;
registerSessionCacheClearer(forgetWallPosition);
const RESTORE_POSITION = import.meta.env.VITE_MAINTENANCE_WALL_POSITION !== "false";
const MERGE_REFRESH = import.meta.env.VITE_MAINTENANCE_MERGE_REFRESH !== "false";
const MAX_PAGE_SIZE = 200;

// missing＝台账未提供项目周期（plan v1.3 R5：期限缺失要以明确状态可见，而非空白）。
// 台账导入生产之前 415 个项目全部 missing——若筛选器没有这一档，整面卡墙会
// 无声全空，用户无从区分「没项目」和「周期未维护」。默认仍是进行中（#37）。
// payment_complete＝回款已完成（2026-09-04 客户反馈：收满回款的项目不用再盯），
// 由合同额+回款推得且优先于三个期限桶；只对持有合同财务权限的账号展示与放行。
export type LifecycleFilter = "ongoing" | "ended" | "missing" | "payment_complete" | "all";
export type ProjectSort = "name" | "attention" | "orders" | "known_cost" | "cost_ratio";

function accessDenied(error: unknown) {
  const response = (error as { response?: { status?: number; data?: { detail?: { code?: string } } } })?.response;
  const code = response?.data?.detail?.code;
  return response?.status === 401 || response?.status === 403 || response?.status === 404
    || (response?.status === 422 && (code === "sort_requires_cost_permission"
      || code === "cost_contract_permission_required"));
}

// 老版本没有 access_revision。金额信封的 restricted 是整次请求的授权结果，
// not_imported、partial 等则是项目自身的数据状态，不参与权限判断。
function financialRestrictions(row: BoardProjectRow) {
  return [
    row.contract_amount_inc_tax, row.collection_preview_inc_tax, row.cost_ratio_pct,
    row.known_apply_cost_inc_tax, row.known_apply_cost_ex_tax,
    row.expense_cost_inc_tax, row.requisition_cost_inc_tax,
  ].map((field) => field?.state === "restricted").join(",");
}

type WallSnapshot = { access?: string; business?: string; restrictions?: string; total: number };

function pageSnapshot(data: BoardProjects, previous?: WallSnapshot) {
  return {
    access: data.access_revision,
    business: data.business_revision,
    restrictions: data.rows.length ? financialRestrictions(data.rows[0]) : previous?.restrictions,
    total: data.total,
  };
}

function readError(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response
    ?.data?.detail;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail === "object" && "message" in detail) {
    return String((detail as { message: unknown }).message);
  }
  return "项目列表加载失败";
}

export function forgetWallPosition() {
  lastVisit = undefined;
}

interface WallQuery {
  lifecycle: LifecycleFilter;
  status?: CardStatus;
  keyword: string;
  sort: ProjectSort;
  businessTypes: BoardBusinessTypeCode[];
  revoke: () => void;
}

export function useProjectWall({ lifecycle, status, keyword, sort, businessTypes, revoke }: WallQuery) {
  const [sameSession] = useState(() => {
    const keys = ["token", "role", "permissions"];
    const initial = keys.map((key) => localStorage.getItem(key));
    return () => keys.every((key, index) => localStorage.getItem(key) === initial[index]);
  });
  useEffect(() => {
    const check = () => { if (!sameSession()) revoke(); };
    window.addEventListener("storage", check);
    return () => window.removeEventListener("storage", check);
  }, [sameSession, revoke]);
  const snapshot = useRef<WallSnapshot>();
  const [hiddenByBusinessType, setHiddenByBusinessType] = useState(0);
  const location = useLocation();
  const navigationType = useNavigationType();
  const pendingScroll = useRef<number>();
  const [rows, setRows] = useState<BoardProjectRow[]>([]);
  const [page, setPage] = useState(1);
  const [done, setDone] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<{
    message: string;
    page: number;
    replace: boolean;
    restoreY?: number;
  } | null>(null);
  const sentinel = useRef<HTMLDivElement | null>(null);
  // 并发保护：筛选一变就作废在途请求的结果，避免旧响应盖掉新筛选
  const requestSeq = useRef(0);

  const load = useCallback(
    async (nextPage: number, replace: boolean, restoreY?: number, restarted = false): Promise<boolean> => {
      if (!sameSession()) {
        revoke();
        return false;
      }
      const seq = ++requestSeq.current;
      setLoading(true);
      setError(null);
      try {
        const filters = {
          lifecycle,
          card_status: status,
          sort,
          business_type: boardBusinessTypeParam(businessTypes),
        };
        // 排序可能因登记而变化，刷新时重读已加载的各页，再一次性替换，避免跳回第一页。
        const loaded: BoardProjectRow[] = [];
        // 普通列表重读连续前缀时合成一页。搜索、页内状态筛选或超出上限时沿用原分页。
        const merge = MERGE_REFRESH && replace && !status && !keyword.trim()
          && nextPage * PAGE_SIZE <= MAX_PAGE_SIZE;
        const page_size = merge ? nextPage * PAGE_SIZE : PAGE_SIZE;
        const lastPage = merge ? 1 : nextPage;
        let previous = snapshot.current;
        for (let current = replace ? 1 : nextPage; current <= lastPage; current++) {
          const params = { ...filters, page: current, page_size };
          const { data } = keyword.trim()
            ? await searchBoardProjects({ q: keyword.trim(), ...params })
            : await getBoardProjects(params);
          if (seq !== requestSeq.current) return false;
          const next = pageSnapshot(data, previous);
          if (!sameSession()
            || (previous && previous.access !== next.access)
            || (previous?.restrictions !== undefined && previous.restrictions !== next.restrictions)) {
            revoke();
            return false;
          }
          if (current > 1 && previous && (previous.business !== next.business || previous.total !== next.total)) {
            // 同样数量的项目也会因登记而换序。只重读一次完整前缀，连续变更时等待手动重试。
            if (next.business === undefined && previous.total !== next.total) {
              // 老服务无法区分范围缩小与业务增删，不继续显示原范围。
              setRows([]);
              setHiddenByBusinessType(0);
              setPage(1);
            }
            if (!restarted) return load(nextPage, true, restoreY, true);
            setError({ message: "项目列表持续变化，请稍后重试。", page: nextPage, replace: true, restoreY });
            setDone(true);
            return false;
          }
          previous = next;
          loaded.push(...data.rows);
          // card_status 按候选页过滤，某页 0 命中也可能还有下一页。
          const finished = current * data.page_size >= data.total;
          if (finished || current === lastPage) {
            snapshot.current = next;
            pendingScroll.current = restoreY;
            setRows((prev) => replace ? loaded : [...prev, ...loaded]);
            setHiddenByBusinessType(data.business_type_hidden ?? 0);
            setPage(merge ? nextPage : current);
            setDone(finished);
            break;
          }
        }
        return true;
      } catch (err) {
        if (seq !== requestSeq.current) return false;
        if (!sameSession() || accessDenied(err)) {
          revoke();
          return false;
        }
        // 暂时失败保留当前筛选下的卡片，重试仍请求原分页或刷新范围。
        setError({ message: readError(err), page: nextPage, replace, restoreY });
        setDone(true);
        return false;
      } finally {
        if (seq === requestSeq.current) setLoading(false);
      }
    },
    [lifecycle, status, keyword, sort, businessTypes, sameSession, revoke],
  );
  // 上传流程跨越“预检 → 人工确认”，期间筛选可能已变化。旧 onApply 闭包只
  // 通过这个 ref 调用当前 render 的 load，避免旧筛选主动成为最新请求。
  const latestLoad = useRef(() => load(page, true));
  latestLoad.current = () => load(page, true);

  useVisibleMaintenanceRefresh(async () => {
    if (loading) return false;
    await load(page, true);
    return true; // 加载失败由列表提示手动重试。
  }, "changes");

  useEffect(() => {
    const visit = RESTORE_POSITION && navigationType === "POP" && lastVisit?.key === location.key
      ? lastVisit : undefined;
    setPage(1);
    setRows([]);
    setDone(false);
    setHiddenByBusinessType(0);
    pendingScroll.current = undefined;
    void load(visit?.page ?? 1, true, visit?.y);
    return () => { requestSeq.current += 1; };
  }, [load, location.key, navigationType]);

  useLayoutEffect(() => {
    if (pendingScroll.current === undefined || loading) return;
    window.scrollTo(0, pendingScroll.current);
    pendingScroll.current = undefined;
    lastVisit = undefined;
  }, [rows, loading]);

  useEffect(() => {
    // 同页快速刷新可能把 loading 的开关合成一次提交。列表替换时也要按新请求序号重新观察。
    const node = sentinel.current;
    if (!node || done || loading) return undefined;
    // 同一帧可多次收到交叉通知。刷新或筛选切换也会使旧观察器失效。
    const seq = requestSeq.current;
    let active = true;
    const observer = new IntersectionObserver((entries) => {
      if (active && seq === requestSeq.current && entries[0]?.isIntersecting) {
        void load(page + 1, false);
      }
    });
    observer.observe(node);
    return () => { active = false; observer.disconnect(); };
  }, [done, loading, page, load, rows]);

  const rememberPosition = useCallback(() => {
    if (RESTORE_POSITION) lastVisit = { key: location.key, page, y: window.scrollY };
  }, [location.key, page]);
  const retry = () => {
    if (error) void load(error.page, error.replace, error.restoreY);
  };
  return {
    rows, loading, done, error, hiddenByBusinessType, sentinel,
    rememberPosition, retry, refresh: () => latestLoad.current(),
  };
}
