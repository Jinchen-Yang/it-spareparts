import { AppstoreOutlined, CameraOutlined, DownOutlined, InboxOutlined, MoreOutlined } from "@ant-design/icons";
import { Button, Drawer, Dropdown, Layout, Space, Typography } from "antd";
import { useEffect, useState } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import type { User } from "../api";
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
  { to: "/accounts", label: "账号管理" },
  { to: "/cycle-sell", label: "维修可买" },
  { to: "/warehouse", label: "库房管理" },
  { to: "/xgj-inventory", label: "库存上架" },
];

export default function AppNavigation({ user, onSignOut, mobile }: { user: User | null; onSignOut: () => Promise<void>; mobile: boolean }) {
  const location = useLocation();
  const [moreOpen, setMoreOpen] = useState(false);
  useEffect(() => setMoreOpen(false), [location.pathname, mobile, user?.id]);
  const grade = new URLSearchParams(location.search).get("grade") === "bad" ? "bad" : "good";
  const productHome = mobile || location.pathname.startsWith("/m/") ? `/m/pn?grade=${grade}` : "/pn";
  const entries = (user?.role === "admin" ? [...secondaryEntries, ...adminEntries] : secondaryEntries).map((item) => {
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

  return <><Layout.Header className="shell-header app-header">
    <Link to={productHome} className="brand-link"><span className="brand-mark" aria-hidden="true">PN</span><Typography.Text strong>备件图库</Typography.Text></Link>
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
        <nav id="mobile-more-navigation" className="mobile-more-navigation" aria-label="更多导航">{entries.map((entry) => "external" in entry && entry.external
          ? <a key={entry.to} href={entry.to}>{entry.label}</a>
          : <NavLink key={entry.to} to={entry.to} onClick={() => setMoreOpen(false)}>{entry.label}</NavLink>)}</nav>
        <div className="mobile-account-actions"><Typography.Text title={user.display_name}>{user.display_name}</Typography.Text><Button onClick={() => void onSignOut()}>退出登录</Button></div>
      </Drawer>
    </>}
  </>;
}
