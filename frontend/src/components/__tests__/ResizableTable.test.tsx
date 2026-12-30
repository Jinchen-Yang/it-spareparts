import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen } from "../../test/antdRender";
import type { ReactNode, SyntheticEvent } from "react";
import { cloneElement } from "react";

type ResizeHandler = (event: SyntheticEvent, data: { size: { width: number; height: number } }) => void;

// 用可控的 Resizable 替身截获 onResize，并把当前 width 写到 <th data-width> 便于断言。
const resizeState = vi.hoisted(() => ({
  handler: null as ResizeHandler | null,
  renders: 0,
  handlers: new Map<number, ResizeHandler>(),
}));

vi.mock("react-resizable", () => ({
  Resizable: ({ width, onResize, children }: { width: number; onResize: ResizeHandler; children: ReactNode }) => {
    resizeState.renders += 1;
    resizeState.handler = onResize;
    resizeState.handlers.set(width, onResize);
    return cloneElement(children as React.ReactElement, { "data-width": width });
  },
}));

import ResizableTable from "../ResizableTable";

const frames = new Map<number, FrameRequestCallback>();
let frameId = 0;
function flushFrame() {
  const callbacks = [...frames.values()];
  frames.clear();
  callbacks.forEach((cb) => cb(performance.now()));
}
function fireResize(width: number) {
  if (!resizeState.handler) throw new Error("表头尚未挂载 onResize");
  resizeState.handler({} as SyntheticEvent, { size: { width, height: 0 } });
}

const columns = [{ key: "name", dataIndex: "name", title: "名称" }];
// antd 在 scroll.x 下会额外渲染一行 aria-hidden 的测量行，同样含列标题文本；只取真正的表头 th。
function headerCell(): HTMLElement {
  const th = screen.getAllByText("名称").find((el) => el.tagName === "TH");
  if (!th) throw new Error("表头未渲染");
  return th;
}
const dataSource = [{ key: "1", name: "备件 A" }];

beforeEach(() => {
  resizeState.renders = 0;
  resizeState.handlers.clear();
  frames.clear();
  vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => { frames.set(++frameId, cb); return frameId; });
  vi.spyOn(window, "cancelAnimationFrame").mockImplementation((id) => { frames.delete(id); });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });

it("一帧内连续多次拖动只在下一帧提交一次，取最后一次宽度", () => {
  render(<ResizableTable columns={columns as never} dataSource={dataSource as never} />);
  const th = headerCell();
  expect(th.getAttribute("data-width")).toBe("160");
  const before = resizeState.renders;

  act(() => { for (let w = 161; w <= 170; w += 1) fireResize(w); });
  // 帧未刷新：没有任何提交，表头宽度与渲染次数都不变
  expect(th.getAttribute("data-width")).toBe("160");
  expect(resizeState.renders).toBe(before);
  expect(frames.size).toBe(1);

  act(flushFrame);
  expect(th.getAttribute("data-width")).toBe("170");
  expect(resizeState.renders).toBe(before + 1);
  expect(frames.size).toBe(0);
});

it("跨帧的拖动按帧依次生效，且低于最小宽时钳到 60", () => {
  render(<ResizableTable columns={columns as never} dataSource={dataSource as never} />);
  const th = headerCell();
  act(() => { fireResize(200); });
  act(flushFrame);
  expect(th.getAttribute("data-width")).toBe("200");
  act(() => { fireResize(10); });
  act(flushFrame);
  expect(th.getAttribute("data-width")).toBe("60");
});

it("卸载时取消尚未刷新的帧，不再写状态", () => {
  const { unmount } = render(<ResizableTable columns={columns as never} dataSource={dataSource as never} />);
  act(() => { fireResize(300); });
  expect(frames.size).toBe(1);
  unmount();
  expect(frames.size).toBe(0);
  expect(() => flushFrame()).not.toThrow();
});

it("拖动宽度按 storageKey 持久化，与帧合并无关地写入最终值", () => {
  render(<ResizableTable storageKey="t" columns={columns as never} dataSource={dataSource as never} />);
  act(() => { fireResize(220); fireResize(240); });
  act(flushFrame);
  expect(JSON.parse(localStorage.getItem("rtw:t") || "{}")).toEqual({ name: 240 });
});

it("表头与表体正常渲染，默认列宽按文字列补 160（回归）", () => {
  render(<ResizableTable columns={columns as never} dataSource={dataSource as never} />);
  expect(headerCell()).toHaveAttribute("data-width", "160");
  expect(screen.getByText("备件 A")).toBeInTheDocument();
});

it("同帧拖动不同列时，每列都保留其最后一次宽度", () => {
  const pair = [
    { ...columns[0], width: 150 },
    { key: "code", dataIndex: "code", title: "型号", width: 170 },
  ];
  render(<ResizableTable storageKey="two" columns={pair} dataSource={dataSource} />);
  const name = resizeState.handlers.get(150)!;
  const code = resizeState.handlers.get(170)!;
  act(() => {
    name({} as SyntheticEvent, { size: { width: 215, height: 0 } });
    code({} as SyntheticEvent, { size: { width: 325, height: 0 } });
    name({} as SyntheticEvent, { size: { width: 245, height: 0 } });
  });
  expect(frames.size).toBe(1);
  act(flushFrame);
  expect(JSON.parse(localStorage.getItem("rtw:two") || "{}")).toEqual({ name: 245, code: 325 });
});

it("待提交帧在切换表格时失效，不能改写另一张表的列宽", () => {
  localStorage.setItem("rtw:second", JSON.stringify({ name: 215 }));
  const { rerender } = render(<ResizableTable storageKey="first" columns={columns} dataSource={dataSource} />);
  act(() => { fireResize(265); });
  rerender(<ResizableTable storageKey="second" columns={columns} dataSource={dataSource} />);
  act(flushFrame);
  expect(headerCell()).toHaveAttribute("data-width", "215");
  expect(localStorage.getItem("rtw:first")).toBeNull();
});

it("切到尚无存储的表格时不继承原表宽度", () => {
  const { rerender } = render(<ResizableTable storageKey="first" columns={columns} dataSource={dataSource} />);
  act(() => { fireResize(265); });
  act(flushFrame);
  expect(headerCell()).toHaveAttribute("data-width", "265");
  rerender(<ResizableTable storageKey="second" columns={columns} dataSource={dataSource} />);
  expect(headerCell()).toHaveAttribute("data-width", "160");
});
