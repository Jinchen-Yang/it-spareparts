import { Button, Card, Layout, Result, Spin } from "antd";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { replacePage, shopBase, unifiedMode } from "./deployment";
import { loginRedirect } from "./auth/mainSession";
import { PageCacheProvider, preloadProductPage } from "./cache/PageCache";
import { GlobalUploadProvider } from "./uploads/GlobalUploadProvider";
import { AuthProvider, useAuth } from "./auth/AuthContext";
import LoginPage from "./pages/LoginPage";
import ProductListPage from "./pages/ProductListPage";
import CloudServiceProvider from "./components/CloudServiceProvider";
import PageLoadBoundary from "./components/PageLoadBoundary";
import AppNavigation from "./components/AppNavigation";
import useMobileViewport from "./components/useMobileViewport";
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
const CycleSellPage = lazy(() => import("./pages/CycleSellPage"));
const WarehousePage = lazy(() => import("./pages/WarehousePage"));
const XgjInventoryPage = lazy(() => import("./pages/XgjInventoryPage"));
const ModelPartsPage = lazy(() => import("./pages/ModelPartsPage"));

function ProductRoute({ detail = false, mobile }: { detail?: boolean; mobile: boolean }) {
  const location = useLocation();
  const mobilePath = location.pathname.startsWith("/m/");
  if (mobile !== mobilePath) {
    const path = mobile ? `/m${location.pathname}` : location.pathname.slice(2);
    return <Navigate to={`${path}${location.search}${location.hash}`} replace />;
  }
  return detail ? <ProductDetailPage mobile={mobile} /> : <ProductListPage mobile={mobile} />;
}

function MainSiteRedirect({ accounts = false }: { accounts?: boolean }) {
  const started = useRef(false);
  const [blocked, setBlocked] = useState(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const url = accounts ? "/accounts" : loginRedirect();
    if (url) replacePage(url);
    else setBlocked(true);
  }, [accounts]);
  if (!blocked) return <div className="loading-panel" role="status">正在前往备件主站…</div>;
  return <Result status="warning" title="无法进入电商子公司" subTitle="请检查浏览器是否允许 Cookie，或联系管理员核对商城权限。"
    extra={<Button type="primary" href="/">返回备件主站</Button>} />;
}

function AppContent() {
  const auth = useAuth();
  const location = useLocation();
  const mobile = useMobileViewport();

  // 已登录的深链也先回统一入口确认，沿用登录回跳保留原路径、查询及锚点。
  if (unifiedMode && auth.status === "authenticated" && auth.mainAccess?.loginNotice) {
    return <MainSiteRedirect />;
  }

  return (
    <Layout className={`app-layout${auth.user && mobile ? " has-mobile-navigation" : ""}${unifiedMode ? " unified-shop" : ""}`}>
      <AppNavigation user={auth.user} mainAccess={auth.mainAccess} onSignOut={auth.signOut} mobile={mobile} />
      <Layout.Content>
        {(auth.status === "checking" || auth.status === "logging_out") && <div className="loading-panel auth-loading" role="status"><Spin /><span>{auth.status === "checking" ? "正在恢复登录状态…" : "正在退出登录…"}</span></div>}
        {auth.status === "anonymous" && (unifiedMode ? <MainSiteRedirect /> : <LoginPage />)}
        {(auth.status === "error" || auth.status === "logout_error") && <div className="page"><Card><Result status="warning" title={auth.status === "logout_error" ? "退出尚未完成" : "暂时无法连接服务"} subTitle={auth.notice} extra={<Button type="primary" onClick={auth.status === "logout_error" ? () => void auth.signOut() : auth.retry}>{auth.status === "logout_error" ? "重试退出" : "重新连接"}</Button>} /></Card></div>}
        {auth.status === "authenticated" && auth.user && <PageCacheProvider key={`${auth.user.id}:${auth.user.role}`}><CloudServiceProvider><GlobalUploadProvider userId={auth.user.id}><div className="page product-page">
          <PageLoadBoundary key={location.pathname}><Suspense fallback={<div className="loading-panel" role="status"><Spin /><span>正在打开页面…</span></div>}><Routes>
            <Route path="/pn" element={<ProductRoute mobile={mobile} />} />
            <Route path="/pn/:id" element={<ProductRoute detail mobile={mobile} />} />
            <Route path="/m/pn" element={<ProductRoute mobile={mobile} />} />
            <Route path="/m/pn/:id" element={<ProductRoute detail mobile={mobile} />} />
            <Route path="/m/pn/:id/photos" element={<OriginalPhotosPage />} />
            <Route path="/upload" element={<BulkUploadPage />} />
            <Route path="/m/capture" element={<PhoneCapturePage />} />
            <Route path="/m/capture/legacy" element={<LegacyPhoneCapturePage />} />
            <Route path="/inbox" element={<InboxPage />} />
            <Route path="/catalog-tasks" element={<CatalogTasksPage />} />
            <Route path="/model-parts" element={<ModelPartsPage />} />
            <Route path="/imports" element={<ImportPage admin={auth.user.role === "admin"} />} />
            <Route path="/import-archives" element={auth.user.role === "admin" ? <ImportArchivesPage /> : <Navigate to="/imports" replace />} />
            <Route path="/aliases" element={<AliasMergePage />} />
            <Route path="/accounts" element={unifiedMode
              ? auth.mainAccess?.manage ? <MainSiteRedirect accounts /> : <Navigate to="/pn" replace />
              : auth.user.role === "admin" ? <AccountsPage currentUser={auth.user} onCurrentUserChanged={auth.updateCurrentUser} onCurrentUserPasswordReset={() => auth.expireSession("密码已更新，请重新登录。")} /> : <Navigate to="/pn" replace />} />
            <Route path="/cycle-sell" element={auth.user.role === "admin" ? <CycleSellPage /> : <Navigate to="/pn" replace />} />
            <Route path="/warehouse" element={auth.user.role === "admin" ? <WarehousePage /> : <Navigate to="/pn" replace />} />
            <Route path="/xgj-inventory" element={<XgjInventoryPage isAdmin={auth.user.role === "admin"} />} />
            <Route path="/xgj-browser" element={<Navigate to="/xgj-inventory" replace />} />
            <Route path="*" element={<Navigate to="/pn" replace />} />
          </Routes></Suspense></PageLoadBoundary>
        </div></GlobalUploadProvider></CloudServiceProvider></PageCacheProvider>}
      </Layout.Content>
    </Layout>
  );
}

export default function App() {
  return <BrowserRouter basename={shopBase}><AuthProvider><AppContent /></AuthProvider></BrowserRouter>;
}
