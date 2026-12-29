import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { App } from "antd";
import api from "../../api";
import type { Overview } from "../../api";
import { unifiedSearch, fetchOverview } from "../../api/search";
import type { PartSuggestion, SearchFilters, UnifiedSearchItem, UnifiedSearchResp } from "../../api/search";
import { poolAnalysisReturnPath } from "../../utils/poolAnalysisNavigation";
import { useSubstituteRefresh } from "./useSubstituteRefresh";

const errMsg = (e: any) =>
  !e?.response ? "无法连接服务器，请检查网络后重试"
  : e?.response?.data?.detail || `加载失败（${e?.response?.status ?? "?"}），请稍后重试`;

const filterKeys = ["part_type", "interface", "capacity_min", "capacity_max", "category_major", "category_minor"] as const;
function readFilters(params: URLSearchParams): SearchFilters {
  const filters: SearchFilters = {};
  for (const key of filterKeys) {
    const value = params.get(key);
    if (!value) continue;
    if (key === "capacity_min" || key === "capacity_max") {
      const number = Number(value);
      if (Number.isFinite(number) && number >= 0) filters[key] = number;
    } else filters[key] = value;
  }
  return filters;
}

/** 由 URL 同步搜索、精确命中后自动选中及型号全景。补查相似项不得覆盖主动选择。 */
export function usePartSearch(onDenied: () => void) {
  const [session] = useState(() => localStorage.getItem("token"));
  const accessDenied = (error?: unknown, overview = false) => {
    const status = (error as { response?: { status?: number } })?.response?.status;
    // 旧型号深链可能确实不存在，保留全景接口原来的 404 反馈。
    return session !== localStorage.getItem("token") || status === 401 || status === 403
      || (!overview && status === 404);
  };
  const { message } = App.useApp();
  const [sp, setSp] = useSearchParams();
  const urlQ = sp.get("q") || "";
  const urlFilters = readFilters(sp);
  const filterQuery = JSON.stringify(urlFilters);
  const urlPartId = sp.get("part_id");
  const urlPn = sp.get("pn");
  const returnToPool = poolAnalysisReturnPath(sp);

  const [qInput, setQInput] = useState(urlQ);
  const [queryError, setQueryError] = useState(false);
  const [resp, setResp] = useState<UnifiedSearchResp | null>(null);
  const [similarError, setSimilarError] = useState<"changed" | "network" | null>(null);
  const [similarRetry, setSimilarRetry] = useState(0);
  const [resultQuery, setResultQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [ov, setOv] = useState<Overview | null>(null);
  const [loadingOv, setLoadingOv] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 代次守卫：慢响应不得覆盖新请求的结果（与采购页 loadSeqRef 同范式）
  const searchSeq = useRef(0);
  const ovSeq = useRef(0);
  const revoke = () => {
    // 另一并发请求即使在 React 卸载前返回，也不能重新选中型号或改写深链。
    searchSeq.current += 1;
    ovSeq.current += 1;
    onDenied();
  };
  useLayoutEffect(() => () => { ovSeq.current += 1; }, [urlPartId, urlPn]);
  // 编辑中的条件只在提交时写入 URL；刷新和前进/后退可完整重放组合查询
  const [partType, setPartType] = useState<string | undefined>(urlFilters.part_type);
  const [iface, setIface] = useState<string | undefined>(urlFilters.interface);
  const [capMin, setCapMin] = useState<number | null>(urlFilters.capacity_min ?? null);
  const [capMax, setCapMax] = useState<number | null>(urlFilters.capacity_max ?? null);
  // 品类筛选（宋总 2026-07-05：全品类按分类查，不只硬盘）—— 一级 → 二级级联
  const [cats, setCats] = useState<{ major: string; minors: string[] }[]>([]);
  const [catMajor, setCatMajor] = useState<string | undefined>(urlFilters.category_major);
  const [catMinor, setCatMinor] = useState<string | undefined>(urlFilters.category_minor);
  useEffect(() => {
    api.get("/parts/categories").then(({ data }) => setCats(data.categories || [])).catch(() => {});
  }, []);
  const minorOpts = cats.find((c) => c.major === catMajor)?.minors || [];


  // 自动打开的 A 可能被全景接口沿合并链改写为 B。只有本次搜索发起的跳转继承自动选择。
  const automatic = useRef<{ search: number; ids: Set<string>; pendingId?: string }>();
  const location = useLocation();
  useLayoutEffect(() => {
    const chain = automatic.current;
    if (!chain) return;
    // 同一个型号也可能被用户再次打开。只认领预期的这一次路由提交。
    if (chain.pendingId === urlPartId) chain.pendingId = undefined;
    else automatic.current = undefined;
  }, [location.key, urlPartId]);

  /** URL 增量更新：push 进历史（深链/后退语义），replace 用于精确命中自动选中等改写 */
  const patchUrl = (next: Record<string, string | undefined>, replace = false) => {
    if (!replace) automatic.current = undefined;
    setSp((prev) => {
      const merged = new URLSearchParams(prev);
      for (const [k, v] of Object.entries(next)) {
        if (v === undefined || v === "") merged.delete(k);
        else merged.set(k, v);
      }
      return merged;
    }, { replace });
  };

  // 补查期间用户可单独改变全景深链。只有本轮自动选择且仍在查看的型号可以被补查撤下。
  const selection = useRef({ urlPartId, urlPn, patchUrl });
  useLayoutEffect(() => { selection.current = { urlPartId, urlPn, patchUrl }; });

  const runSearch = async (q: string, filters?: SearchFilters, selectExact = !urlPartId && !urlPn) => {
    const seq = ++searchSeq.current;
    automatic.current = undefined;
    setSearching(true);
    setSimilarError(null);
    setError(null);
    try {
      const deferSimilar = import.meta.env.VITE_PART_DEFER_SIMILAR !== "false"
        && !!q.trim() && !Object.keys(filters || {}).length;
      const data = await unifiedSearch(q, {
        pageSize: 20, filters, ...(deferSimilar ? { deferSimilar: true } : {}),
      });
      if (seq !== searchSeq.current) return;   // 已有更新的搜索在跑
      if (accessDenied()) return revoke();
      setResp(data);
      setResultQuery(JSON.stringify([q, filters || {}]));
      if (data.items.length === 0) message.info("没有匹配的型号");
      // 精确即唯一：自动打开唯一主结果的全景（replace 不额外堆历史，后退直接回搜索前）
      if (data.exact && data.items[0]?.part_id && selectExact) {
        const partId = String(data.items[0].part_id);
        automatic.current = { search: seq, ids: new Set([partId]), pendingId: partId };
        patchUrl({ part_id: partId, pn: undefined }, true);
      }
    } catch (e) {
      if (seq !== searchSeq.current) return;
      if (accessDenied(e)) return revoke();
      setResp(null);
      const msg = errMsg(e);
      setError(msg);
      message.error(msg);
    } finally {
      if (seq === searchSeq.current) setSearching(false);
    }
  };

  // 只订阅查询条件；精确命中补写 part_id 不会再发一次搜索。
  useEffect(() => {
    const filters: SearchFilters = JSON.parse(filterQuery);
    setQInput(urlQ);
    setQueryError(false);
    setPartType(filters.part_type);
    setIface(filters.interface);
    setCapMin(filters.capacity_min ?? null);
    setCapMax(filters.capacity_max ?? null);
    setCatMajor(filters.category_major);
    setCatMinor(filters.category_minor);
    if (urlQ.trim() || Object.keys(filters).length) runSearch(urlQ, filters);
    else {
      setResp(null);
      setSimilarError(null);
      setSearching(false);
    }
    return () => { searchSeq.current += 1; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlQ, filterQuery]);

  const loadOverview = async (key: { part_id: number } | { pn_std: string }, refreshToken?: string): Promise<void> => {
    const seq = ++ovSeq.current;
    const changedDuringRead = substitutes.beginRead();
    const chain = automatic.current;
    const background = !!refreshToken && "part_id" in key && ov?.part.id === key.part_id;
    if (!background) setLoadingOv(true);
    setError(null);
    try {
      const data = await (refreshToken ? fetchOverview(key, refreshToken) : fetchOverview(key));
      if (seq !== ovSeq.current) return;
      if (accessDenied()) return revoke();
      if (changedDuringRead(data.part)) return loadOverview(key, refreshToken);
      substitutes.accepted();
      setOv(data);
      // pn 兼容入口 / 旧深链：统一改写成稳定 part_id 深链（replace 不堆历史）
      if (data.part?.id && String(data.part.id) !== sp.get("part_id")) {
        const partId = String(data.part.id);
        if (chain && chain === automatic.current && chain.search === searchSeq.current
          && "part_id" in key && chain.ids.has(String(key.part_id))) {
          chain.ids.add(partId);
          chain.pendingId = partId;
        }
        patchUrl({ part_id: partId, pn: undefined }, true);
      }
    } catch (e) {
      if (seq !== ovSeq.current) return;
      if (accessDenied(e, true)) return revoke();
      // 同型号后台刷新暂时失败，保留当前编辑；失权和不存在仍撤下全景。
      if (background && (e as { response?: { status?: number } })?.response?.status !== 404) {
        substitutes.failed();
        return;
      }
      setOv(null);
      const msg = errMsg(e);
      setError(msg);
      message.error(msg);
    } finally {
      if (seq === ovSeq.current) setLoadingOv(false);
    }
  };

  const substitutes = useSubstituteRefresh({
    ov, session, urlPartId, urlPn,
    refresh: (id, token) => void loadOverview({ part_id: id }, token),
    discard: () => setOv(null),
  });

  // URL part_id / pn → 型号全景（稳定深链；后退/前进保持选中型号）
  useEffect(() => {
    if (urlPartId) {
      const idNum = Number(urlPartId);
      if (!Number.isFinite(idNum) || idNum <= 0) {
        ovSeq.current += 1;
        setLoadingOv(false);
        setOv(null);
        return;
      }
      if (ov?.part?.id === idNum) {
        // 返回已缓存型号时仍要废弃离开期间启动的请求，避免 A→慢B→A 后 B 覆盖 A。
        ovSeq.current += 1;
        setLoadingOv(false);
        return;
      }
      loadOverview({ part_id: idNum });
    } else if (urlPn) {
      loadOverview({ pn_std: urlPn });
    } else {
      ovSeq.current += 1;
      setLoadingOv(false);
      setOv(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlPartId, urlPn]);

  const onSearch = () => {
    const nextFilters = {
      part_type: partType, interface: iface,
      capacity_min: capMin == null ? undefined : String(capMin),
      capacity_max: capMax == null ? undefined : String(capMax),
      category_major: catMajor, category_minor: catMinor,
    };
    const filters = readFilters(new URLSearchParams(
      Object.entries(nextFilters).filter((entry): entry is [string, string] => entry[1] !== undefined),
    ));
    const query = qInput.trim();
    if (!query && !Object.keys(filters).length) {
      setQueryError(true);
      return;
    }
    setQueryError(false);
    // 新条件产生一条历史；同条件重查用 replace 刷新，不堆历史，也不重复发请求。
    const unchanged = query === urlQ && JSON.stringify(filters) === filterQuery;
    patchUrl({ ...nextFilters, q: query, part_id: undefined, pn: undefined }, unchanged && !urlPartId && !urlPn);
    if (unchanged) runSearch(query, filters, true);
  };

  /** 点击结果行：part_id 深链（push 进历史，后退回到列表） */
  const openPart = (it: UnifiedSearchItem) => {
    if (it.part_id) patchUrl({ part_id: String(it.part_id), pn: undefined });
    else patchUrl({ pn: it.pn_std, part_id: undefined });   // 极端兜底：无 id 走 pn 兼容
  };
  /** 替代料等只有 PN 的入口：pn 兼容深链（加载后自动改写成 part_id） */
  const openByPn = (pn: string) => patchUrl({ pn, part_id: undefined });

  const currentResults = !searching && resultQuery === JSON.stringify([urlQ, urlFilters]) ? resp : null;
  // 旧服务默认把相似项和主项一起返回。只有明确标记待补齐时才补查。
  useEffect(() => {
    if (!currentResults?.similar_deferred || !currentResults.exact) return;
    const controller = new AbortController();
    const seq = searchSeq.current;
    const id = currentResults.items[0]?.part_id;
    const active = () => !controller.signal.aborted && seq === searchSeq.current;
    setSimilarError(null);
    unifiedSearch(urlQ, { pageSize: 20, signal: controller.signal }).then((full) => {
      if (!active()) return;
      if (accessDenied()) return revoke();
      // 查询间可能发生型号合并或别名更改，不能将另一主项的候选拼到旧结果。
      if (!id || !full.exact || full.ambiguous || full.items.length !== 1 || full.items[0]?.part_id !== id) {
        setResp(null);
        setSimilarError("changed");
        // 补查也可能先于路由提交自动选择，此时用当前查询覆盖待提交的跳转。
        const selected = selection.current;
        const chain = automatic.current;
        if (chain?.search === seq && (chain.pendingId || chain.ids.has(selected.urlPartId ?? ""))) {
          ovSeq.current += 1;
          setLoadingOv(false);
          setOv(null);
          setError(null);
          selected.patchUrl({ part_id: undefined, pn: undefined }, true);
        } else {
          // 用户刚选了另一个型号，新全景还在路上时也不能留下旧全景。
          setOv(prev => prev && String(prev.part.id) !== selected.urlPartId && prev.part.pn_std !== selected.urlPn
            ? null : prev);
        }
        automatic.current = undefined;
        return;
      }
      setResp(prev => prev === currentResults
        ? { ...prev, similar_deferred: false, similar_items: full.similar_items } : prev);
    }).catch((error) => {
      if (!active()) return;
      if (accessDenied(error)) return revoke();
      setSimilarError("network");
    });
    return () => controller.abort();
  }, [currentResults, urlQ, similarRetry]);

  const selectSuggestion = (item: PartSuggestion) => {
    const unchanged = item.pn_std === urlQ && filterQuery === "{}";
    // 选定具体型号后按该 PN 查询；身份仍用 part_id 打开现有全景深链。
    patchUrl({ q: item.pn_std, part_id: String(item.part_id), pn: undefined,
      ...Object.fromEntries(filterKeys.map((key) => [key, undefined])) });
    if (unchanged) runSearch(item.pn_std, {}, false);
  };
  const retry = () => {
    if (urlPartId) loadOverview({ part_id: Number(urlPartId) });
    else if (urlPn) loadOverview({ pn_std: urlPn });
    else if (urlQ || Object.keys(urlFilters).length) runSearch(urlQ, urlFilters);
  };

  return {
    returnToPool, urlPartId, urlPn, ov, loadingOv, loadOverview, session,
    substituteControls: substitutes.controls,
    currentResults, searching, error, retry, similarError,
    retrySimilar: () => setSimilarRetry(n => n + 1),
    retrySearch: () => runSearch(urlQ, urlFilters),
    openPart, openByPn, selectSuggestion, onSearch,
    qInput, setQInput, queryError, setQueryError,
    cats, minorOpts, catMajor, setCatMajor, catMinor, setCatMinor,
    partType, setPartType, iface, setIface, capMin, setCapMin, capMax, setCapMax,
  };
}
