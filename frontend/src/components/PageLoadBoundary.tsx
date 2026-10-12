import { Component, type ReactNode } from "react";
import { Button, Result } from "antd";

/** 路由资源加载失败不卸载外层的持久上传队列，也不擅自刷新页面。 */
export default class PageLoadBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    return this.state.failed ? <Result status="warning" title="页面暂时未能打开" subTitle="请检查网络后重新打开。当前上传队列仍会继续运行。" extra={<Button onClick={() => window.location.reload()}>重新打开</Button>} /> : this.props.children;
  }
}
