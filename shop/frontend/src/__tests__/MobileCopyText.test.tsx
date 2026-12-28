// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ConfigProvider } from "antd";
import { tokens } from "../tokens";
import MobileCopyText, { type MobileCopyTextProps } from "../components/MobileCopyText";

function view(props: MobileCopyTextProps) {
  return <ConfigProvider theme={{ token: { motion: false } }}><MobileCopyText {...props} /></ConfigProvider>;
}

function clipboard(writeText?: (text: string) => Promise<void>) {
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: writeText ? { writeText } : undefined });
}

function deferred() {
  let resolve!: () => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<void>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

const originalClipboard = Object.getOwnPropertyDescriptor(navigator, "clipboard");

beforeEach(() => {
  clipboard();
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
    matches: false, media: query, onchange: null, addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })));
});

afterEach(() => {
  cleanup();
  if (originalClipboard) Object.defineProperty(navigator, "clipboard", originalClipboard);
  else Reflect.deleteProperty(navigator, "clipboard");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("手机标题和描述复制", () => {
  it("分别复制父层传入的原文，保留首尾空白和换行，仅写入成功后提示", async () => {
    const first = deferred();
    const writeText = vi.fn<(text: string) => Promise<void>>().mockReturnValueOnce(first.promise).mockResolvedValue(undefined);
    clipboard(writeText);
    const title = "  坏件 · H3C-PN-001  ";
    const description = "  仅供拆件使用\n外观见瑕疵图。\n";
    render(view({ title, description }));

    fireEvent.click(screen.getByRole("button", { name: "复制标题" }));
    expect(writeText).toHaveBeenNthCalledWith(1, title);
    expect(screen.queryByRole("status")).toBeNull();
    await act(async () => { first.resolve(); });
    expect(screen.getByRole("status").textContent).toBe("标题已复制");

    fireEvent.click(screen.getByRole("button", { name: "复制描述" }));
    expect(writeText).toHaveBeenNthCalledWith(2, description);
    expect((await screen.findByRole("status")).textContent).toBe("描述已复制");
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it.each([
    { title: null, description: undefined },
    { title: " \n\t", description: "\n  " },
  ])("空内容明确待补全，不调用剪贴板：%j", (props) => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    clipboard(writeText);
    render(view(props));
    expect(screen.getByText("标题待补全")).toBeTruthy();
    expect(screen.getByText("描述待补全")).toBeTruthy();
    const title = screen.getByRole("button", { name: "复制标题" }) as HTMLButtonElement;
    const description = screen.getByRole("button", { name: "复制描述" }) as HTMLButtonElement;
    expect(title.disabled).toBe(true);
    expect(description.disabled).toBe(true);
    fireEvent.click(title);
    fireEvent.click(description);
    expect(writeText).not.toHaveBeenCalled();
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it.each(["unavailable", "rejected"])("剪贴板 %s 时展示完整只读原文，自动选中并允许重新全选，不报成功", async (failure) => {
    if (failure === "rejected") clipboard(vi.fn().mockRejectedValue(new DOMException("Denied", "NotAllowedError")));
    const description = "  好件描述\n已检查，参数见商品资料。\n";
    render(view({ title: "商品标题", description }));
    fireEvent.click(screen.getByRole("button", { name: "复制描述" }));
    const original = await screen.findByRole("textbox", { name: "描述原文" }) as HTMLTextAreaElement;
    expect(original.readOnly).toBe(true);
    const border = document.createElement("span"); border.style.borderColor = tokens.color.border;
    expect(original.style.borderColor).toBe(border.style.borderColor);
    expect(original.value).toBe(description);
    expect(document.activeElement).toBe(original);
    expect(original.selectionStart).toBe(0);
    expect(original.selectionEnd).toBe(description.length);
    expect(screen.getByText(/自动复制未完成，请长按原文复制/)).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();

    original.setSelectionRange(2, 4);
    fireEvent.click(screen.getByRole("button", { name: "全选原文" }));
    expect(document.activeElement).toBe(original);
    expect(original.selectionStart).toBe(0);
    expect(original.selectionEnd).toBe(description.length);
    expect(screen.queryByRole("status")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "复制标题" }));
    const titleOriginal = await screen.findByRole("textbox", { name: "标题原文" }) as HTMLTextAreaElement;
    expect(titleOriginal.value).toBe("商品标题");
    expect(screen.queryByRole("textbox", { name: "描述原文" })).toBeNull();
  });

  it("内容改变会清除已显示的手动复制原文和成功提示", async () => {
    const { rerender } = render(view({ title: "旧标题", description: "旧描述" }));
    fireEvent.click(screen.getByRole("button", { name: "复制标题" }));
    await screen.findByRole("textbox", { name: "标题原文" });

    rerender(view({ title: "新标题", description: "新描述" }));
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByText(/自动复制未完成/)).toBeNull();

    clipboard(vi.fn().mockResolvedValue(undefined));
    fireEvent.click(screen.getByRole("button", { name: "复制描述" }));
    await screen.findByRole("status");
    rerender(view({ title: "另一个标题", description: "另一个描述" }));
    expect(screen.queryByRole("status")).toBeNull();
  });

  it.each(["resolved", "rejected"])("切换商品后忽略旧剪贴板请求的迟到 %s 回调", async (result) => {
    const old = deferred();
    const writeText = vi.fn<(text: string) => Promise<void>>().mockReturnValueOnce(old.promise).mockResolvedValue(undefined);
    clipboard(writeText);
    const oldProps = { title: "旧标题", description: "旧描述" };
    const { rerender } = render(view(oldProps));
    fireEvent.click(screen.getByRole("button", { name: "复制标题" }));
    rerender(view({ title: "新标题", description: "新描述" }));
    // 即使切回相同文本，旧请求也不能改变当前反馈。
    rerender(view(oldProps));
    fireEvent.click(screen.getByRole("button", { name: "复制描述" }));
    expect((await screen.findByRole("status")).textContent).toBe("描述已复制");

    await act(async () => {
      if (result === "resolved") old.resolve();
      else old.reject(new Error("旧权限请求被拒绝"));
    });
    expect(screen.getByRole("status").textContent).toBe("描述已复制");
    expect(screen.queryByRole("textbox")).toBeNull();
  });
});
