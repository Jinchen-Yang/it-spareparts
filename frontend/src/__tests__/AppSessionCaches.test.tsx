import { useState, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "../test/antdRender";
import App from "../App";
import { registerSessionCacheClearer } from "../sessionPreferences";

const { membership, permissions, beta } = vi.hoisted(() => ({
  membership: vi.fn(), permissions: vi.fn(), beta: vi.fn(),
}));
vi.mock("../api", () => ({ getSessionPermissions: permissions, getBetaFeatures: beta }));
vi.mock("../api/unified", () => ({ getMembership: membership }));
vi.mock("../context/TaxBasis", () => ({
  TaxBasisProvider: ({ children }: { children: ReactNode }) => children,
}));
vi.mock("../pages/LoginPage", () => ({ default: () => <div>登录页</div> }));

// 模拟项目墙返回位置和价格参考等模块级缓存。读取首帧，防止新页面挂载后才清理。
const cache = new Map<string, string>();
const clear = vi.fn(() => cache.clear());
registerSessionCacheClearer(clear);
vi.mock("../AppShell", () => ({
  default: function Shell() {
    const [initial] = useState(() => cache.get("lastVisit") ?? "空");
    return <div>{localStorage.getItem("name")} 的首次读取为{initial}</div>;
  },
}));

function changeAccount(name: string) {
  localStorage.setItem("name", name);
  localStorage.setItem("permissions", '{"page_maintenance":true}');
  localStorage.setItem("token", "token-" + name);
}

function publish(key: string | null) {
  const event = new Event("storage");
  Object.defineProperties(event, { key: { value: key }, storageArea: { value: localStorage } });
  window.dispatchEvent(event);
}

beforeEach(() => {
  localStorage.clear();
  window.history.replaceState({}, "", "/maintenance");
  changeAccount("甲");
  membership.mockResolvedValue({ data: { itsp: true, shop: false } });
  permissions.mockResolvedValue({ data: {} });
  beta.mockResolvedValue({ data: {} });
});
afterEach(() => {
  cleanup();
  cache.clear();
  vi.unstubAllEnvs();
  vi.clearAllMocks();
});

describe.each(["true", "false"])("统一模式 %s", (unified) => {
  beforeEach(async () => {
    vi.stubEnv("VITE_UNIFIED_MODE", unified);
    render(<App />);
    await screen.findByText("甲 的首次读取为空");
    cache.set("lastVisit", "甲的项目");
    clear.mockClear();
  });

  it.each(["storage", "focus"])("%s 发现换号时，在新页面读取前清掉旧状态", async (source) => {
    await act(async () => { publish("permissions"); publish("token"); });
    expect(clear).not.toHaveBeenCalled();
    changeAccount("乙");
    await act(async () => {
      if (source === "storage") publish("token");
      else window.dispatchEvent(new Event("focus"));
    });
    expect(screen.getByText(/乙 的首次读取/)).toHaveTextContent("乙 的首次读取为空");
    expect(clear).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem("token")).toBe("token-乙");
    expect(localStorage.getItem("permissions")).toBe('{"page_maintenance":true}');
    expect(Boolean(membership.mock.calls.length)).toBe(unified === "true");
  });

  it("另一标签清空存储时也释放当前标签的内存缓存", async () => {
    localStorage.clear();
    await act(async () => { publish(null); });
    expect(screen.getByText("登录页")).toBeInTheDocument();
    expect(clear).toHaveBeenCalledTimes(1);
    expect(cache.size).toBe(0);
  });
});
