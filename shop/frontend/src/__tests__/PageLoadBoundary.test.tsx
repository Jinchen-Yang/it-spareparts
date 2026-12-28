// @vitest-environment jsdom
import { Suspense, lazy, useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import PageLoadBoundary from "../components/PageLoadBoundary";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });
it("旧版本或断网导致路由chunk失败时保留外层任务，导航其他页面可恢复", async () => {
  vi.spyOn(console, "error").mockImplementation(() => undefined);
  const FailedPage = lazy(async () => { throw new Error("Failed to fetch dynamically imported module"); });
  function Shell() {
    const [route, setRoute] = useState("failed"), [progress, setProgress] = useState(0);
    return <><button onClick={() => setProgress((value) => value + 1)}>后台任务 {progress}</button><button onClick={() => setRoute("other")}>前往其他页面</button><PageLoadBoundary key={route}><Suspense fallback="打开中">{route === "failed" ? <FailedPage /> : <h1>其他页面</h1>}</Suspense></PageLoadBoundary></>;
  }
  render(<Shell />);
  await screen.findByText("页面暂时未能打开");
  expect(screen.getByRole("button", { name: "重新打开" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "后台任务 0" }));
  expect(screen.getByRole("button", { name: "后台任务 1" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "前往其他页面" }));
  expect(screen.getByRole("heading", { name: "其他页面" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "后台任务 1" })).toBeTruthy();
});
