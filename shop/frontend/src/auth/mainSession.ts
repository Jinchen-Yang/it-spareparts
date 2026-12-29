import { mainSiteUrl } from "../deployment";
import { ApiError } from "../api/client";

const lastRedirect = "shop.loginRedirect";

export interface MainAccess {
  itsp: boolean;
  manage: boolean;
  loginNotice: boolean;
}

export function resetLoginRedirect() {
  sessionStorage.removeItem(lastRedirect);
}

/** 已登录主站却无法恢复商城 Cookie 时，避免两个应用之间反复跳转。 */
export function loginRedirect() {
  const now = Date.now();
  const last = Number(sessionStorage.getItem(lastRedirect));
  if (last && now - last < 30_000) return null;
  sessionStorage.setItem(lastRedirect, String(now));
  return mainSiteUrl("/");
}

async function mainRequest(token: string, action: "me" | "logout", signal?: AbortSignal) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  signal?.addEventListener("abort", abort, { once: true });
  const timeout = setTimeout(abort, 15_000);
  try {
    const response = await fetch("/api/unified/" + action, {
      method: action === "me" ? "GET" : "POST", credentials: "same-origin", cache: "no-store", redirect: "error",
      headers: { Authorization: `Bearer ${token}` }, signal: controller.signal,
    });
    if (response.status === 401) {
      if (action === "logout") return;
      throw new ApiError(401, "主站登录已失效");
    }
    if (action === "me" && response.status === 403) throw new ApiError(403, "商城访问权限已撤销");
    if (!response.ok) throw new Error("统一入口暂不可用");
    if (action === "me") {
      const access = await response.json();
      if (access?.shop !== true) throw new ApiError(401, "未开通电商子公司");
      const itsp = access.itsp === true;
      return { itsp, manage: itsp && access.manage === true, loginNotice: access.login_notice === true };
    }
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new Error("暂时无法连接统一入口，请稍后重试。");
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}

/** 由主站核对 Bearer 和 HttpOnly Cookie，避免登录途中只更新了一侧凭证。 */
export function verifyMainSession(token: string, signal: AbortSignal) {
  return mainRequest(token, "me", signal);
}

export async function logoutMainSession(token: string) {
  // 仅清理退出发起者的状态。网络失败后由本页保留原令牌以重试服务端撤销。
  const current = localStorage.getItem("token");
  if (current && current !== token) return;
  if (current === token) {
    for (const key of ["role", "name", "permissions", "beta_features", "maintenance_project_profit_basis", "tax_basis", "token"]) {
      localStorage.removeItem(key);
    }
  }
  await mainRequest(token, "logout");
}
