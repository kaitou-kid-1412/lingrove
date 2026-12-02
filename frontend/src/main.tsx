import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { ConfigProvider, theme } from "antd";
import zhCN from "antd/locale/zh_CN";
import "antd/dist/reset.css";
import App from "./App";
import "./styles.css";

const FONT_STACK =
  '"Inter", "SF Pro Display", -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif';

// BrowserRouter must wrap <App />: every page uses router hooks (useLocation / useNavigate).
ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <ConfigProvider
        locale={zhCN}
        theme={{
          algorithm: theme.defaultAlgorithm,
          token: {
            colorPrimary: "#5b5bf7",
            colorInfo: "#5b5bf7",
            colorSuccess: "#16a34a",
            colorWarning: "#f59e0b",
            colorError: "#ef4444",
            colorTextBase: "#0f172a",
            colorBgLayout: "#f6f7fb",
            colorBorder: "rgba(15, 23, 42, 0.12)",
            colorBorderSecondary: "rgba(15, 23, 42, 0.07)",
            borderRadius: 10,
            borderRadiusLG: 16,
            fontSize: 13.5,
            fontFamily: FONT_STACK,
            controlHeight: 34,
            wireframe: false,
          },
          components: {
            Button: {
              fontWeight: 600,
              primaryShadow: "0 10px 22px -12px rgba(91, 91, 247, 0.9)",
              defaultShadow: "none",
            },
            Table: {
              headerBg: "transparent",
              headerColor: "#6b7891",
              headerSplitColor: "transparent",
              rowHoverBg: "#f7f8ff",
              borderColor: "rgba(15, 23, 42, 0.06)",
              cellPaddingBlock: 15,
              headerBorderRadius: 0,
            },
            Tag: { defaultBg: "#f1f3f9", defaultColor: "#4b5872" },
            Segmented: { itemSelectedBg: "#ffffff", trackBg: "#eef0f7" },
            Modal: { contentBg: "#ffffff", headerBg: "#ffffff" },
            Tabs: { itemSelectedColor: "#5b5bf7", inkBarColor: "#5b5bf7" },
            Input: { activeShadow: "0 0 0 3px rgba(91, 91, 247, 0.12)" },
          },
        }}
      >
        <App />
      </ConfigProvider>
    </BrowserRouter>
  </React.StrictMode>,
);
