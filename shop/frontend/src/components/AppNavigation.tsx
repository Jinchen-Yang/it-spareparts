import {
  AppstoreOutlined, CameraOutlined, CloudUploadOutlined, ClusterOutlined, DownOutlined, FileExcelOutlined,
  InboxOutlined, MenuFoldOutlined, MenuUnfoldOutlined, MergeCellsOutlined, MoreOutlined, ProfileOutlined,
  ShopOutlined, SwapOutlined, TeamOutlined, ToolOutlined, UnorderedListOutlined, UserOutlined, DatabaseOutlined,
} from "@ant-design/icons";
import { Button, Drawer, Dropdown, Layout, Space, Typography } from "antd";
import { useEffect, useState } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import type { User } from "../api";
import type { MainAccess } from "../auth/mainSession";
import { mainSiteUrl, unifiedMode } from "../deployment";
import "./AppNavigation.css";

const secondaryEntries = [
  { to: "/model-parts", label: "机型备件池" },
  { to: "/catalog-tasks", label: "资料待办" },
  { to: "/upload", label: "批量上传" },
  { to: "/imports", label: "库存" },
  { to: "/aliases", label: "PN 合并" },
];
const adminEntries = [
  { to: "/collaboration", label: "Excel 协作表", external: true },
  { to: "/accounts", label: "账号管理", external: unifiedMode },
  { to: "/cycle-sell", label: "维修可买" },
  { to: "/warehouse", label: "库房管理" },
  { to: "/xgj-inventory", label: "库存上架" },
];

const icons: Record<string, React.ReactNode> = {
  "/model-parts": <ClusterOutlined />, "/catalog-tasks": <ProfileOutlined />,
  "/upload": <CloudUploadOutlined />, "/imports": <UnorderedListOutlined />,
  "/aliases": <MergeCellsOutlined />, "/collaboration": <FileExcelOutlined />,
  "/accounts": <TeamOutlined />, "/cycle-sell": <ToolOutlined />,
  "/warehouse": <DatabaseOutlined />, "/xgj-inventory": <ShopOutlined />,
};

function UnifiedDesktop({ user, entries, pageTitle, onSignOut, itsp }: {
  user: User;
  itsp: boolean;
  entries: { to: string; label: string; external?: boolean }[];
  pageTitle: string;
  onSignOut: () => Promise<void>;
}) {
  const [collapsed, setCollapsed] = useState(false);
  const { pathname } = useLocation();
  return <>
    <aside className={`shop-sidebar${collapsed ? " is-collapsed" : ""}`}>
      <Link to="/pn" className="shop-brand" aria-label="备件智能管理系统">
        <span className="brand-mark">IT</span><span>备件智能管理系统</span>
      </Link>
      <nav aria-label="主导航">
        <NavLink to="/pn" title="商品" aria-label="商品"><AppstoreOutlined /><span>商品</span></NavLink>
        <NavLink to="/m/capture" title="拍照建档" aria-label="拍照建档"><CameraOutlined /><span>拍照建档</span></NavLink>
        <NavLink to="/inbox" title="共享收件箱" aria-label="共享收件箱"><InboxOutlined /><span>共享收件箱</span></NavLink>
        {entries.map(({ to, label, external }) => external
          ? <a key={to} href={to} title={label} aria-label={label}>{icons[to]}<span>{label}</span></a>
          : <NavLink key={to} to={to} title={label} aria-label={label}
              className={({ isActive }) => isActive || (to === "/imports" && pathname === "/import-archives") ? "active" : ""}>
              {icons[to]}<span>{label}</span>
            </NavLink>)}
      </nav>
    </aside>
    <Layout.Header className="shell-header shop-header">
      <Button type="text" className="shop-collapse" aria-label={collapsed ? "展开导航" : "收起导航"}
        icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />} onClick={() => setCollapsed(!collapsed)} />
      {itsp ? <nav aria-label="切换企业" className="shop-switch">
        <a href="/">备件主站</a><SwapOutlined aria-hidden="true" /><strong aria-current="true">电商子公司</strong>
      </nav> : <strong>电商子公司</strong>}
      <span className="shop-title">{pageTitle}</span>
      <div className="shop-actions">
        <span className="account-name" title={user.display_name}><UserOutlined /> {user.display_name}</span>
        <a href={mainSiteUrl("/change-password")}>修改密码</a>
        <Button onClick={() => void onSignOut()}>退出登录</Button>
      </div>
    </Layout.Header>
  </>;
}

export default function AppNavigation({ user, mainAccess, onSignOut, mobile }: {
  user: User | null; mainAccess?: MainAccess; onSignOut: () => Promise<void>; mobile: boolean;
}) {
  const location = useLocation();
  const [moreOpen, setMoreOpen] = useState(false);
  useEffect(() => setMoreOpen(false), [location.pathname, mobile, user?.id]);
  const grade = new URLSearchParams(location.search).get("grade") === "bad" ? "bad" : "good";
  const productHome = mobile || location.pathname.startsWith("/m/") ? `/m/pn?grade=${grade}` : "/pn";
  const allowedAdminEntries = adminEntries.filter(item =>
    item.to === "/xgj-inventory" ? Boolean(user)
    : unifiedMode && item.to === "/accounts" ? mainAccess?.manage : user?.role === "admin");
  const entries = [...secondaryEntries, ...allowedAdminEntries].map((item) => {
    if (user?.inventree_enabled && item.to === "/cycle-sell") return { ...item, label: "维修投递记录" };
    if (user?.inventree_enabled && user.inventree_backend !== "shop" && item.to === "/imports") return { ...item, label: "导入记录与导出" };
    if (user?.inventree_enabled && item.to === "/aliases") return { ...item, label: "PN 合并记录" };
    return item;
  });
  const moreActive = entries.some((entry) => location.pathname.startsWith(entry.to)) || location.pathname === "/import-archives";
  const pageTitle = location.pathname.endsWith("/photos") ? "PN 原图"
    : /^\/(m\/)?pn\/[^/]+$/.test(location.pathname) ? "商品详情"
    : /^\/(m\/)?pn$/.test(location.pathname) ? "商品"
    : location.pathname === "/m/capture/legacy" ? "恢复本机旧贴码照片"
    : location.pathname === "/m/capture" ? "拍照建档"
    : location.pathname === "/inbox" ? "共享收件箱"
    : location.pathname === "/import-archives" ? "原始工作簿档案"
    : entries.find((entry) => entry.to === location.pathname)?.label || "商品";

  useEffect(() => {
    if (unifiedMode) document.title = `${pageTitle} · 电商子公司 · 备件智能管理系统`;
  }, [pageTitle]);
  if (unifiedMode && !user) return null;
  if (unifiedMode && !mobile && user) {
    return <UnifiedDesktop user={user} entries={entries} pageTitle={pageTitle} onSignOut={onSignOut} itsp={mainAccess?.itsp === true} />;
  }

  return <><Layout.Header className="shell-header app-header">
    <Link to={productHome} className="brand-link"><span className="brand-mark" aria-hidden="true">{unifiedMode ? "IT" : "PN"}</span><Typography.Text strong>{unifiedMode ? "电商子公司" : "备件图库"}</Typography.Text></Link>
    {user ? mobile ? <Typography.Text className="mobile-page-title" title={pageTitle}>{pageTitle}</Typography.Text> : <>
      <nav className="app-nav" aria-label="主导航">
        <NavLink to={productHome}>商品</NavLink>
        <NavLink to="/m/capture">拍照建档</NavLink>
        <NavLink to="/inbox">共享收件箱</NavLink>
        <Dropdown trigger={["click"]} menu={{ items: entries.map((entry) => ({
          key: entry.to,
          label: "external" in entry && entry.external ? <a href={entry.to}>{entry.label}</a> : <Link to={entry.to}>{entry.label}</Link>,
        })) }}>
          <Button type="text" className={moreActive ? "navigation-more is-active" : "navigation-more"}>更多<DownOutlined aria-hidden="true" /></Button>
        </Dropdown>
      </nav>
      <Space className="account-actions"><Typography.Text className="account-name" title={user.display_name}>{user.display_name}</Typography.Text><Button onClick={() => void onSignOut()}>退出登录</Button></Space>
    </> : <span className="brand-eyebrow">PN 图库 + 库存</span>}
  </Layout.Header>
    {user && mobile && <>
      <nav className="mobile-tabbar" aria-label="手机主导航">
        <NavLink to={productHome}><AppstoreOutlined aria-hidden="true" /><span>商品</span></NavLink>
        <NavLink to="/m/capture"><CameraOutlined aria-hidden="true" /><span>拍照建档</span></NavLink>
        <NavLink to="/inbox"><InboxOutlined aria-hidden="true" /><span>共享收件箱</span></NavLink>
        <button type="button" className={moreActive || moreOpen ? "is-active" : ""} aria-expanded={moreOpen} aria-controls="mobile-more-navigation" onClick={() => setMoreOpen(true)}><MoreOutlined aria-hidden="true" /><span>更多</span></button>
      </nav>
      <Drawer title="更多" placement="bottom" height="auto" open={moreOpen} onClose={() => setMoreOpen(false)} rootClassName="mobile-navigation-drawer" destroyOnHidden>
        <nav id="mobile-more-navigation" className="mobile-more-navigation" aria-label="更多导航">
          {unifiedMode && mainAccess?.itsp && <a href="/">备件主站</a>}
          {unifiedMode && <a href={mainSiteUrl("/change-password")}>修改密码</a>}
          {entries.map((entry) => "external" in entry && entry.external
          ? <a key={entry.to} href={entry.to}>{entry.label}</a>
          : <NavLink key={entry.to} to={entry.to} onClick={() => setMoreOpen(false)}>{entry.label}</NavLink>)}</nav>
        <div className="mobile-account-actions"><Typography.Text title={user.display_name}>{user.display_name}</Typography.Text><Button onClick={() => void onSignOut()}>退出登录</Button></div>
      </Drawer>
    </>}
  </>;
}
