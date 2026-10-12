import { Button, Card, Layout, Result, Space, Spin, Typography } from "antd";
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { useEffect, useState } from "react";
import { GlobalUploadProvider } from "./uploads/GlobalUploadProvider";
import { AuthProvider, useAuth } from "./auth/AuthContext";
import LoginPage from "./pages/LoginPage";
import ProductListPage from "./pages/ProductListPage";
import ProductDetailPage from "./pages/ProductDetailPage";
import AccountsPage from "./pages/AccountsPage";
import BulkUploadPage from "./pages/BulkUploadPage";
import PhoneCapturePage from "./pages/PhoneCapturePage";
import OriginalPhotosPage from "./pages/OriginalPhotosPage";
import ImportPage from "./pages/ImportPage";
import ImportArchivesPage from "./pages/ImportArchivesPage";
import CollaborationPage from "./pages/CollaborationPage";
import AliasMergePage from "./pages/AliasMergePage";
import CloudServiceProvider from "./components/CloudServiceProvider";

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
          <nav className="app-nav" aria-label="主导航"><NavLink to={productHome}>商品</NavLink><NavLink to="/upload">批量上传</NavLink><NavLink to="/m/capture">拍照建档</NavLink><NavLink to="/imports">库存</NavLink><NavLink className="desktop-action" to="/aliases">PN 合并</NavLink>{auth.user.role === "admin" && <><NavLink to="/collaboration">Excel 协作表</NavLink><NavLink to="/accounts">账号管理</NavLink></>}</nav>
          <Space className="account-actions"><Typography.Text className="account-name">{auth.user.display_name}</Typography.Text><Button onClick={() => void auth.signOut()}>退出登录</Button></Space>
        </> : <span className="brand-eyebrow">PN 图库 + 库存</span>}
      </Layout.Header>
      <Layout.Content>
        {(auth.status === "checking" || auth.status === "logging_out") && <div className="loading-panel auth-loading" role="status"><Spin /><span>{auth.status === "checking" ? "正在恢复登录状态…" : "正在退出登录…"}</span></div>}
        {auth.status === "anonymous" && <LoginPage />}
        {(auth.status === "error" || auth.status === "logout_error") && <div className="page"><Card><Result status="warning" title={auth.status === "logout_error" ? "退出尚未完成" : "暂时无法连接服务"} subTitle={auth.notice} extra={<Button type="primary" onClick={auth.status === "logout_error" ? () => void auth.signOut() : auth.retry}>{auth.status === "logout_error" ? "重试退出" : "重新连接"}</Button>} /></Card></div>}
        {auth.status === "authenticated" && auth.user && <CloudServiceProvider key={auth.user.id}><GlobalUploadProvider userId={auth.user.id}><div className="page product-page">
          <Routes>
            <Route path="/pn" element={<ProductRoute />} />
            <Route path="/pn/:id" element={<ProductRoute detail />} />
            <Route path="/m/pn" element={<ProductListPage mobile />} />
            <Route path="/m/pn/:id" element={<ProductDetailPage mobile />} />
            <Route path="/m/pn/:id/photos" element={<OriginalPhotosPage />} />
            <Route path="/upload" element={<BulkUploadPage />} />
            <Route path="/m/capture" element={<PhoneCapturePage />} />
            <Route path="/imports" element={<ImportPage admin={auth.user.role === "admin"} />} />
            <Route path="/import-archives" element={auth.user.role === "admin" ? <ImportArchivesPage /> : <Navigate to="/imports" replace />} />
            <Route path="/collaboration" element={auth.user.role === "admin" ? <CollaborationPage /> : <Navigate to="/imports" replace />} />
            <Route path="/aliases" element={<AliasMergePage />} />
            <Route path="/accounts" element={auth.user.role === "admin" ? <AccountsPage currentUser={auth.user} onCurrentUserChanged={auth.updateCurrentUser} onCurrentUserPasswordReset={() => auth.expireSession("密码已更新，请重新登录。")} /> : <Navigate to="/pn" replace />} />
            <Route path="*" element={<Navigate to="/pn" replace />} />
          </Routes>
        </div></GlobalUploadProvider></CloudServiceProvider>}
      </Layout.Content>
    </Layout>
  );
}

export default function App() {
  return <BrowserRouter><AuthProvider><AppContent /></AuthProvider></BrowserRouter>;
}
