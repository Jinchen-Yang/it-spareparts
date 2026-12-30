import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "../../test/antdRender";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import AppShell from "../../AppShell";
import PageErrorBoundary from "../PageErrorBoundary";
import ErrorBoundary, { recordPreloadFailure } from "../ErrorBoundary";
import { APP_VERSION } from "../../version";

function Boom({ message }: { message?: string }): never {
  throw new Error(message ?? "后端返回了无法解析的行");
}
/** 非 Error 的抛出（如第三方库抛字符串）也要能兜底。 */
function ThrowString(): never {
  throw "纯字符串错误";
}
function Home() { return <div>首页内容</div>; }

beforeEach(() => {
  localStorage.setItem("seen_version", APP_VERSION);
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.removeItem("chunk_reload_at");
});

it("页面正常时原样渲染，不引入额外节点", () => {
  const { container } = render(
    <MemoryRouter><PageErrorBoundary><div>正常页面</div></PageErrorBoundary></MemoryRouter>,
  );
  expect(screen.getByText("正常页面")).toBeInTheDocument();
  expect(container.querySelector(".ant-result")).toBeNull();
});

it("单页渲染抛错只替换内容区，壳层仍在，并能返回首页而不整页刷新", () => {
  render(
    <MemoryRouter initialEntries={["/boom"]}>
      <Routes>
        <Route element={<AppShell allowed={[]} onLogout={() => {}} onToken={() => {}} />}>
          <Route path="/boom" element={<Boom />} />
          <Route path="*" element={<Home />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
  // 壳层品牌仍在：错误没有冒泡到根级边界导致整站白屏
  expect(screen.getByText("备件智能管理系统")).toBeInTheDocument();
  expect(screen.getByText("这一页没能显示出来")).toBeInTheDocument();
  expect(screen.queryByText("后端返回了无法解析的行")).toBeNull();
  expect(console.error).toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "返回首页" }));
  expect(screen.getByText("首页内容")).toBeInTheDocument();
  expect(screen.queryByText("这一页没能显示出来")).toBeNull();
});

it("按 pathname 换 key 即恢复干净状态：A 页崩溃后切到 B 页不再停留在错误态", () => {
  const { rerender } = render(
    <MemoryRouter><PageErrorBoundary key="/a"><Boom /></PageErrorBoundary></MemoryRouter>,
  );
  expect(screen.getByText("这一页没能显示出来")).toBeInTheDocument();
  rerender(<MemoryRouter><PageErrorBoundary key="/b"><div>B 页正常</div></PageErrorBoundary></MemoryRouter>);
  expect(screen.getByText("B 页正常")).toBeInTheDocument();
  expect(screen.queryByText("这一页没能显示出来")).toBeNull();
});

it("非 Error 类型的抛出也能兜底且不回显原始内容", () => {
  render(
    <MemoryRouter><PageErrorBoundary><ThrowString /></PageErrorBoundary></MemoryRouter>,
  );
  expect(screen.getByText("这一页没能显示出来")).toBeInTheDocument();
  expect(screen.queryByText("纯字符串错误")).toBeNull();
});

function withReload(check: (reload: ReturnType<typeof vi.fn>) => void) {
  const reload = vi.fn();
  const original = Object.getOwnPropertyDescriptor(window, "location");
  Object.defineProperty(window, "location", {
    value: { ...window.location, reload },
    configurable: true,
    writable: true,
  });
  try {
    check(reload);
  } finally {
    // 恢复 jsdom 原生 location，避免污染同文件后续用例
    if (original) Object.defineProperty(window, "location", original);
  }
}

it("重新加载走整页刷新", () => {
  withReload((reload) => {
    render(<MemoryRouter><PageErrorBoundary><Boom /></PageErrorBoundary></MemoryRouter>);
    fireEvent.click(screen.getByRole("button", { name: "重新加载" }));
    expect(reload).toHaveBeenCalledTimes(1);
  });
});

it("预取失败不刷新，正式打开该模块时自动刷新，页级和全局共用一次重试", () => {
  const failed = new Error("资源已更新");
  function BrokenPage(): never { throw failed; }
  withReload((reload) => {
    recordPreloadFailure(Object.assign(new Event("vite:preloadError"), { payload: failed }));
    const page = (path: string, content: React.ReactNode) => (
      <ErrorBoundary>
        <MemoryRouter>
          <PageErrorBoundary key={path}>{content}</PageErrorBoundary>
        </MemoryRouter>
      </ErrorBoundary>
    );
    const { rerender } = render(page("/other", <Boom />));
    expect(reload).not.toHaveBeenCalled();
    rerender(page("/failed", <BrokenPage />));
    expect(reload).toHaveBeenCalledTimes(1);
    rerender(page("/failed-again", <BrokenPage />));
    rerender(<ErrorBoundary><BrokenPage /></ErrorBoundary>);
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
