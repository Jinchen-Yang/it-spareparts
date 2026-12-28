/** 只接受商城页面的站内绝对路径。避免反斜杠、代理层二次解码或点段改变目标。 */
export function shopReturnPath(next: string | null): string | null {
  if (!next?.startsWith("/shop/") || /[\x00-\x1f\x7f\\]/.test(next)) return null;
  const path = next.split(/[?#]/, 1)[0];
  if (/%(?:25|2f|5c|3f|23)/i.test(path)) return null;
  try {
    const decoded = decodeURIComponent(path);
    if (/^(?:\/shop\/+api)(?:\/|$)/i.test(decoded) || /[\x00-\x1f\x7f]/.test(decoded)) return null;
    if (decoded.split("/").some((part) => part === "." || part === "..")) return null;
    return next;
  } catch {
    return null;
  }
}

export function openShop(path: string) {
  window.location.replace(path);
}
