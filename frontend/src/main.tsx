import React from "react";
import ReactDOM from "react-dom/client";
import { App as AntdApp, ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import App from "./App";
import ErrorBoundary, { recordPreloadFailure } from "./components/ErrorBoundary";
import { themeConfig } from "./theme";
import "antd/dist/reset.css";
import "./index.css";

window.addEventListener("vite:preloadError", recordPreloadFailure);

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ConfigProvider locale={zhCN} theme={themeConfig}>
      <AntdApp message={{ top: 72 }}>
        <ErrorBoundary>
          <App />
        </ErrorBoundary>
      </AntdApp>
    </ConfigProvider>
  </React.StrictMode>
);
