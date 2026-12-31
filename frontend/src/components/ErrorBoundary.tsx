import { Component, type ReactNode } from "react";
import { Button, Result } from "antd";

type Props = { children: ReactNode };
type State = { hasError: boolean };

// 预取和正式加载都会触发此事件。仅当同一个错误传到渲染边界时才刷新，避免悬停丢失草稿。
const failedPreloads = new WeakSet<Error>();
export function recordPreloadFailure(event: VitePreloadErrorEvent) {
  if (event.payload instanceof Error) failedPreloads.add(event.payload);
}

export function retryFailedPreload(error: unknown) {
  if (!(error instanceof Error) || !failedPreloads.has(error)) return;
  // 发布后旧 chunk 已删除时自动取新入口。30 秒内至多一次，防止离线时循环刷新。
  try {
    const key = "chunk_reload_at";
    if (Date.now() - Number(sessionStorage.getItem(key) || 0) > 30_000) {
      sessionStorage.setItem(key, String(Date.now()));
      window.location.reload();
    }
  } catch {
    // 无法保存防循环标记时保留手动刷新入口。
  }
}

/**
 * 全局错误边界：任一子组件渲染期抛未捕获异常时，展示友好兜底页而非整页白屏，
 * 并提供「刷新 / 退出登录」自救路径（审计 2026-06-28 U-1）。面向非技术业务用户。
 */
export default class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false };

  static getDerivedStateFromError(): State {
    return { hasError: true };
  }

  componentDidCatch(error: unknown, info: unknown) {
    // 仅落控制台，避免在错误处理里再抛错；生产可在此接入前端错误上报。
    console.error("页面渲染异常：", error, info);
    retryFailedPreload(error);
  }

  private reload = () => window.location.reload();

  private relogin = () => {
    try {
      ["token", "role", "name", "permissions"].forEach((k) => localStorage.removeItem(k));
    } catch {
      /* localStorage 不可用时忽略，仍跳登录 */
    }
    window.location.href = "/";
  };

  render() {
    if (!this.state.hasError) return this.props.children;
    return (
      <Result
        status="warning"
        title="页面出错了"
        subTitle="抱歉，页面遇到异常。可先尝试刷新；若仍无法恢复，请退出后重新登录。"
        extra={[
          <Button type="primary" key="reload" onClick={this.reload}>刷新页面</Button>,
          <Button key="relogin" onClick={this.relogin}>退出登录</Button>,
        ]}
      />
    );
  }
}
