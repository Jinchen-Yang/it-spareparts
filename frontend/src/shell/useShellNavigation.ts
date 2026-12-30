import type { MenuProps } from "antd";
import { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { NAV_GROUPS, matchDetailRoute, matchNavItem, type NavItem } from "../nav";

/** 只对可选的代码预取应用网络限制，正式路由加载不受影响。 */
function prefetchCode(load: NavItem["load"]) {
  const network = (navigator as Navigator & {
    connection?: { saveData?: boolean; effectiveType?: string };
  }).connection;
  if (network?.saveData || network?.effectiveType === "slow-2g" || network?.effectiveType === "2g") return;
  void load().catch(() => {});
}

/** 菜单、选中路由和代码预取始终使用当前会话传入的可见页面。 */
export function useShellNavigation(allowed: NavItem[], isMobile: boolean) {
  const location = useLocation();
  const navigate = useNavigate();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [openKeys, setOpenKeys] = useState<string[]>(() => {
    try {
      const stored = localStorage.getItem("sidebar_open_keys");
      return stored ? JSON.parse(stored) : [];
    } catch { return []; }
  });

  // 详情路由（如 /pool-analysis/:id）挂在母页之下：菜单仍高亮母页、面包屑/标题追加详情段
  const detail = matchDetailRoute(location.pathname);
  const active = matchNavItem(location.pathname)
    ?? (detail ? allowed.find((it) => it.key === detail.menuKey) : undefined);

  // 页面标题跟随路由：浏览器标签/收藏夹可辨识
  useEffect(() => {
    const label = detail?.label ?? active?.label;
    document.title = label ? `${label} · 备件智能管理系统` : "备件智能管理系统";
  }, [active, detail]);

  // 视口跨过断点回桌面时收起抽屉，避免转回竖屏时抽屉无操作自动弹开
  useEffect(() => {
    if (!isMobile) setDrawerOpen(false);
  }, [isMobile]);

  // 切页滚动置顶（跳过首帧，保留浏览器后退的原生滚动恢复）
  const firstNav = useRef(true);
  useEffect(() => {
    if (firstNav.current) { firstNav.current = false; return; }
    window.scrollTo(0, 0);
  }, [location.pathname]);

  // 当前路由代码与金额口径请求并行下载；业务内容仍由 TaxPolicyBoundary 把关。
  // 不在 idle 时预取整站，避免图表/导入等无关代码与首屏争抢带宽和主线程。
  const allowedActive = allowed.find((item) => item.key === active?.key);
  const currentLoad = allowedActive
    ? (detail?.load ?? allowedActive.load)
    : undefined;
  useEffect(() => {
    void currentLoad?.().catch(() => {});
  }, [currentLoad]);

  // 分组菜单：group 自动变为可折叠 SubMenu；空组整组隐藏
  const allowedByKey = useMemo(() => new Map(allowed.map((it) => [it.key, it])), [allowed]);
  // 项目卡、数量核对和看板链接共用详情路由。仅匹配主站有权进入的项目面板。
  const prefetchProject = ({ target, relatedTarget }: { target: EventTarget; relatedTarget: EventTarget | null }) => {
    const link = target instanceof Element && target.closest("a[href]");
    if (!(link instanceof HTMLAnchorElement) || link.origin !== window.location.origin
      || link.hasAttribute("download") || (relatedTarget instanceof Node && link.contains(relatedTarget))) return;
    const route = matchDetailRoute(link.pathname);
    if (route?.key === "maintenance-project-panel" && allowedByKey.has(route.menuKey)) prefetchCode(route.load);
  };
  const menuItems: MenuProps["items"] = useMemo(() => {
    const out: NonNullable<MenuProps["items"]> = [];
    for (const g of NAV_GROUPS) {
      const items = g.items
        .map((it) => allowedByKey.get(it.key))
        .filter((it): it is NavItem => it !== undefined)
        .map((it) => ({
          key: it.key, icon: it.icon, label: it.menuLabel ?? it.label,
          // 只预取鼠标/键盘正在指向的目标，失败交给实际导航的错误边界处理。
          onMouseEnter: () => prefetchCode(it.load),
          onFocus: () => prefetchCode(it.load),
        }));
      if (!items.length) continue;
      if (g.label === null) out.push(...items);
      else out.push({
        key: g.key,
        label: g.label,
        icon: null,
        children: items,
      });
    }
    return out;
  }, [allowedByKey]);

  // 当前路由所属组自动展开；手动展开/折叠写入 localStorage
  const activeGroupKeys = useMemo(() => {
    if (!active) return [];
    const group = NAV_GROUPS.find((g) => g.items.some((it) => it.key === active.key));
    return group && group.label !== null ? [group.key] : [];
  }, [active]);

  const resolvedOpenKeys = useMemo(() => {
    const merged = new Set(openKeys);
    for (const k of activeGroupKeys) merged.add(k);
    return Array.from(merged);
  }, [openKeys, activeGroupKeys]);

  const onOpenChange = (keys: string[]) => {
    setOpenKeys(keys);
    try { localStorage.setItem("sidebar_open_keys", JSON.stringify(keys)); } catch {}
  };

  const onMenuClick: MenuProps["onClick"] = (e) => {
    const target = allowed.find((it) => it.key === e.key);
    if (target) navigate(target.path);
    setDrawerOpen(false);
  };

  return {
    pathname: location.pathname,
    active, detail, prefetchProject, drawerOpen, setDrawerOpen,
    menuItems, resolvedOpenKeys, onOpenChange, onMenuClick,
  };
}
