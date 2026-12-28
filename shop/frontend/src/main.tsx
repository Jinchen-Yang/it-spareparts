import React from "react";
import ReactDOM from "react-dom/client";
import { ConfigProvider, App as AntApp } from "antd";
import zhCN from "antd/locale/zh_CN";
import dayjs from "dayjs";
import "dayjs/locale/zh-cn";
import App from "./App";
import { COLORS, themeConfig } from "./theme";
import { unifiedVariables } from "./tokens";
import { unifiedMode } from "./deployment";
import "./index.css";

dayjs.locale("zh-cn");

if (unifiedMode) {
  for (const [name, value] of Object.entries(unifiedVariables)) {
    document.documentElement.style.setProperty(name, value);
  }
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", COLORS.page);
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ConfigProvider locale={zhCN} theme={themeConfig}>
      <AntApp>
        <App />
      </AntApp>
    </ConfigProvider>
  </React.StrictMode>,
);
