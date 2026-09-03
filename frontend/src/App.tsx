import { HashRouter, Navigate, Route, Routes } from "react-router-dom";
import AppShell from "./AppShell";
import { DETAIL_ROUTES, NAV } from "./nav";

// 原型用 HashRouter：打成静态文件后可以直接双击打开或挂在任意路径下给业务方点。
export default function App() {
  return (
    <HashRouter>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<Navigate to="/ready" replace />} />
          {NAV.flatMap((g) => g.items)
            .filter((i) => i.page)
            .map((i) => {
              const Page = i.page!;
              return <Route key={i.key} path={i.path} element={<Page />} />;
            })}
          {DETAIL_ROUTES.map((r) => {
            const Page = r.page;
            return <Route key={r.path} path={r.path} element={<Page />} />;
          })}
          <Route path="*" element={<Navigate to="/ready" replace />} />
        </Route>
      </Routes>
    </HashRouter>
  );
}
