import { Component, type ErrorInfo, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { Button, Result } from "antd";
import { retryFailedPreload } from "./ErrorBoundary";

type Props = { children: ReactNode; onHome: () => void };

class PageErrorBoundaryInner extends Component<Props, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error("页面渲染异常", error, info.componentStack);
    retryFailedPreload(error);
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <Result
        status="warning"
        title="这一页没能显示出来"
        subTitle="请重新加载，或从菜单打开其他页面。如果问题持续出现，请把页面名称和出错时间告诉管理员。"
        extra={[
          <Button type="primary" key="reload" onClick={() => window.location.reload()}>重新加载</Button>,
          <Button key="home" onClick={this.props.onHome}>返回首页</Button>,
        ]}
      />
    );
  }
}

// 壳层按路径重置该边界，切换页面后不再显示上一页的错误。
export default function PageErrorBoundary({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  return <PageErrorBoundaryInner onHome={() => navigate("/")}>{children}</PageErrorBoundaryInner>;
}
