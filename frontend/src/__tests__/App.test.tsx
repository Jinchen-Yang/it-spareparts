// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("建设中首页", () => {
  it("保留建设中提示，并显示真实健康接口的连接结果", async () => {
    const fetchStub = vi.fn().mockResolvedValue(new Response('{"status":"ok"}'));
    vi.stubGlobal("fetch", fetchStub);

    render(<App />);

    expect(screen.getByRole("heading", { name: "PN 图库 + 库存" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "商品功能尚未开放" })).toBeTruthy();
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("服务已连接"));
    expect(fetchStub).toHaveBeenCalledWith("/api/health", expect.objectContaining({ method: "GET" }));
  });

  it("连接失败可重试，错误期间不显示业务可用", async () => {
    const fetchStub = vi.fn()
      .mockResolvedValueOnce(new Response("暂不可用", { status: 503 }))
      .mockResolvedValueOnce(new Response('{"status":"ok"}'));
    vi.stubGlobal("fetch", fetchStub);

    render(<App />);

    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("连接暂不可用"));
    expect(screen.getByRole("heading", { name: "商品功能尚未开放" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重新检查" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("服务已连接"));
    expect(fetchStub).toHaveBeenCalledTimes(2);
  });

  it("不将格式异常的成功响应误报为服务已连接", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response('{"status":"unknown"}')));

    render(<App />);

    await waitFor(() => expect(screen.getByRole("status").textContent).toContain("连接暂不可用"));
  });
});
