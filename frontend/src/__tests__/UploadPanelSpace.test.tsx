// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import FloatingUploadPanel from "../components/FloatingUploadPanel";
import { PnUploadQueue, type PnUploadItem } from "../uploads/PnUploadQueue";

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("面板出现、展开、折叠和消失时按实际高度更新页面避让空间", () => {
  let resize = () => {};
  const disconnect = vi.fn();
  vi.stubGlobal("ResizeObserver", class {
    constructor(callback: () => void) { resize = callback; }
    observe() {}
    disconnect = disconnect;
  });
  let height = 72;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(() => ({ height }) as DOMRect);
  const queue = new PnUploadQueue(vi.fn(), vi.fn());
  const item: PnUploadItem = { id: 1, pn: null, name: "合成照片.jpg", stage: "paused", progress: 0, uploaded: false, retryable: false };
  const view = render(<FloatingUploadPanel queue={queue} items={[]} storageNotice={null} restoring={false} />);
  const space = () => document.documentElement.style.getPropertyValue("--upload-panel-height");
  expect(space()).toBe("");
  view.rerender(<FloatingUploadPanel queue={queue} items={[item]} storageNotice={null} restoring={false} />);
  expect(space()).toBe("72px");
  fireEvent.click(screen.getByRole("button", { name: /待完成/ }));
  height = 420;
  act(() => resize());
  expect(space()).toBe("420px");
  fireEvent.click(screen.getByRole("button", { name: /待完成/ }));
  height = 72;
  act(() => resize());
  expect(space()).toBe("72px");
  view.rerender(<FloatingUploadPanel queue={queue} items={[]} storageNotice={null} restoring={false} />);
  expect(space()).toBe("");
  expect(disconnect).toHaveBeenCalledOnce();
  queue.dispose();
});
