/// <reference types="vite/client" />

// 契约生成脚本直接用 Node 加载 API 模块，此时没有 Vite 环境。
export const unifiedMode = import.meta.env?.VITE_UNIFIED_MODE === "true";
export const shopBase = unifiedMode ? "/shop/" : import.meta.env?.BASE_URL || "/";

/** 只改写商城本地地址，保留已带前缀的链接、OSS 签名和浏览器对象 URL。 */
export function shopUrl(path: string): string {
  if (!path.startsWith("/") || path.startsWith("//") || path.startsWith(shopBase)) return path;
  return shopBase + path.slice(1);
}

export function mainSiteUrl(path: "/" | "/change-password") {
  const { pathname, search, hash } = window.location;
  const next = pathname.startsWith(shopBase) ? pathname + search + hash : shopBase;
  return path + "?next=" + encodeURIComponent(next);
}

export function replacePage(path: string) {
  window.location.replace(path);
}
