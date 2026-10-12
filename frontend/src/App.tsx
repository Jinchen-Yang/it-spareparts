import { Button, Card, Layout, Result, Space, Spin, Typography } from "antd";
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { lazy, Suspense, useEffect, useState } from "react";
import { PageCacheProvider, preloadProductPage } from "./cache/PageCache";
import { GlobalUploadProvider } from "./uploads/GlobalUploadProvider";
import { AuthProvider, useAuth } from "./auth/AuthContext";
import LoginPage from "./pages/LoginPage";
import ProductListPage from "./pages/ProductListPage";
import CloudServiceProvider from "./components/CloudServiceProvider";
import PageLoadBoundary from "./components/PageLoadBoundary";
const ProductDetailPage = lazy(preloadProductPage);
const AccountsPage = lazy(() => import("./pages/AccountsPage"));
const BulkUploadPage = lazy(() => import("./pages/BulkUploadPage"));
const PhoneCapturePage = lazy(() => import("./pages/PhoneCapturePage"));
const LegacyPhoneCapturePage = lazy(() => import("./pages/LegacyPhoneCapturePage"));
const InboxPage = lazy(() => import("./pages/InboxPage"));
const CatalogTasksPage = lazy(() => import("./pages/CatalogTasksPage"));
const OriginalPhotosPage = lazy(() => import("./pages/OriginalPhotosPage"));
const ImportPage = lazy(() => import("./pages/ImportPage"));
const ImportArchivesPage = lazy(() => import("./pages/ImportArchivesPage"));
const AliasMergePage = lazy(() => import("./pages/AliasMergePage"));

function ProductRoute({ detail = false }: { detail?: boolean }) {
  const location = useLocation();
  const [mobile, setMobile] = useState(() => window.matchMedia("(max-width: 700px)").matches);
  useEffect(() => { const media = window.matchMedia("(max-width: 700px)"); const change = () => setMobile(media.matches); media.addEventListener("change", change); return () => media.removeEventListener("change", change); }, []);
  return mobile ? <Navigate to={`/m${location.pathname}${location.search}`} replace /> : detail ? <ProductDetailPage /> : <ProductListPage />;
}

function AppContent() {
  const auth = useAuth();
  const location = useLocation();
  const grade = new URLSearchParams(location.search).get("grade") === "bad" ? "bad" : "good";
  const productHome = location.pathname.startsWith("/m/") ? `/m/pn?grade=${grade}` : "/pn";

  return (
    <Layout className="app-layout">
      <Layout.Header className="shell-header app-header">
        <Link to={productHome} className="brand-link"><span className="brand-mark" aria-hidden="true">PN</span><Typography.Text strong>备件图库</Typography.Text></Link>
        {auth.user ? <>
          <nav className="app-nav" aria-label="主导航"><NavLink to={productHome}>商品</NavLink><NavLink to="/inbox">共享收件箱</NavLink><NavLink to="/catalog-tasks">资料待办</NavLink><NavLink to="/upload">批量上传</NavLink><NavLink to="/m/capture">拍照建档</NavLink><NavLink to="/imports">库存</NavLink><NavLink className="desktop-action" to="/aliases">PN 合并</NavLink>{auth.user.role === "admin" && <><a href="/collaboration">Excel 协作表</a><NavLink to="/accounts">账号管理</NavLink></>}</nav>
          <Space className="account-actions"><Typography.Text className="account-name">{auth.user.display_name}</Typography.Text><Button onClick={() => void auth.signOut()}>退出登录</Button></Space>
        </> : <span className="brand-eyebrow">PN 图库 + 库存</span>}
      </Layout.Header>
      <Layout.Content>
        {(auth.status === "checking" || auth.status === "logging_out") && <div className="loading-panel auth-loading" role="status"><Spin /><span>{auth.status === "checking" ? "正在恢复登录状态…" : "正在退出登录…"}</span></div>}
        {auth.status === "anonymous" && <LoginPage />}
        {(auth.status === "error" || auth.status === "logout_error") && <div className="page"><Card><Result status="warning" title={auth.status === "logout_error" ? "退出尚未完成" : "暂时无法连接服务"} subTitle={auth.notice} extra={<Button type="primary" onClick={auth.status === "logout_error" ? () => void auth.signOut() : auth.retry}>{auth.status === "logout_error" ? "重试退出" : "重新连接"}</Button>} /></Card></div>}
        {auth.status === "authenticated" && auth.user && <PageCacheProvider key={`${auth.user.id}:${auth.user.role}`}><CloudServiceProvider><GlobalUploadProvider userId={auth.user.id}><div className="page product-page">
          <PageLoadBoundary key={location.pathname}><Suspense fallback={<div className="loading-panel" role="status"><Spin /><span>正在打开页面…</span></div>}><Routes>
            <Route path="/pn" element={<ProductRoute />} />
            <Route path="/pn/:id" element={<ProductRoute detail />} />
            <Route path="/m/pn" element={<ProductListPage mobile />} />
            <Route path="/m/pn/:id" element={<ProductDetailPage mobile />} />
            <Route path="/m/pn/:id/photos" element={<OriginalPhotosPage />} />
            <Route path="/upload" element={<BulkUploadPage />} />
            <Route path="/m/capture" element={<PhoneCapturePage />} />
            <Route path="/m/capture/legacy" element={<LegacyPhoneCapturePage />} />
            <Route path="/inbox" element={<InboxPage />} />
            <Route path="/catalog-tasks" element={<CatalogTasksPage />} />
            <Route path="/imports" element={<ImportPage admin={auth.user.role === "admin"} />} />
            <Route path="/import-archives" element={auth.user.role === "admin" ? <ImportArchivesPage /> : <Navigate to="/imports" replace />} />
            <Route path="/aliases" element={<AliasMergePage />} />
            <Route path="/accounts" element={auth.user.role === "admin" ? <AccountsPage currentUser={auth.user} onCurrentUserChanged={auth.updateCurrentUser} onCurrentUserPasswordReset={() => auth.expireSession("密码已更新，请重新登录。")} /> : <Navigate to="/pn" replace />} />
            <Route path="*" element={<Navigate to="/pn" replace />} />
          </Routes></Suspense></PageLoadBoundary>
        </div></GlobalUploadProvider></CloudServiceProvider></PageCacheProvider>}
      </Layout.Content>
    </Layout>
  );
}

export default function App() {
  return <BrowserRouter><AuthProvider><AppContent /></AuthProvider></BrowserRouter>;
}
