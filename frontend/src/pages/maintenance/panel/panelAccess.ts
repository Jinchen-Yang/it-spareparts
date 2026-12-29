import { useCallback, useLayoutEffect, useRef, useState } from "react";

/** 项目可能因权限收紧被隐藏为 404。三种响应均使此前拿到的项目快照失效。 */
export function isPanelAccessError(error: unknown): boolean {
  const status = (error as { response?: { status?: number } })?.response?.status;
  return status === 401 || status === 403 || status === 404;
}

/** storage 通知可能晚于点击或响应。请求前后都要同步核对打开面板时的身份。 */
export function usePanelOwner(onSessionChanged?: () => void, listen = true, canContinue?: () => boolean) {
  const [owner] = useState(() => ({
    token: localStorage.getItem("token"),
    permissions: localStorage.getItem("permissions"),
  }));
  const [sessionChanged, setSessionChanged] = useState(false);
  const invalidated = useRef(false);
  const mounted = useRef(true);

  const invalidate = useCallback(() => {
    if (!mounted.current || invalidated.current) return;
    invalidated.current = true;
    setSessionChanged(true);
    onSessionChanged?.();
  }, [onSessionChanged]);

  const checkOwner = useCallback(() => {
    if (!mounted.current || invalidated.current) return false;
    // 父级可能刚收到并发请求的拒绝，此时 React 还没卸载子弹窗。
    if (canContinue && !canContinue()) return false;
    if (owner.token === localStorage.getItem("token")
      && owner.permissions === localStorage.getItem("permissions")) return true;
    invalidate();
    return false;
  }, [owner, invalidate, canContinue]);

  useLayoutEffect(() => {
    mounted.current = true;
    if (listen) window.addEventListener("storage", checkOwner);
    return () => {
      mounted.current = false;
      if (listen) window.removeEventListener("storage", checkOwner);
    };
  }, [checkOwner, listen]);

  return { checkOwner, sessionChanged, invalidate };
}
