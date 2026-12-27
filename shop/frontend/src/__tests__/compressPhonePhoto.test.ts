// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { compressPhonePhoto } from "../capture/compressPhonePhoto";

let decodedWidth: number;
let decodedHeight: number;
let decodeMode: "load" | "error" | "pending";
let encodeMode: "jpeg" | "null" | "empty" | "wrong-type" | "pending";
let noContext: boolean;
let images: MockImage[];
let canvases: HTMLCanvasElement[];
let encodings: Array<{ width: number; height: number; type?: string; quality?: number; complete: BlobCallback }>;
let context: { fillStyle: string; imageSmoothingEnabled: boolean; imageSmoothingQuality: string; fillRect: ReturnType<typeof vi.fn>; drawImage: ReturnType<typeof vi.fn> };
const createObjectURL = vi.fn();
const revokeObjectURL = vi.fn();

class MockImage {
  naturalWidth = decodedWidth;
  naturalHeight = decodedHeight;
  onload: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  private source = "";

  constructor() { images.push(this); }

  get src() { return this.source; }
  set src(value: string) {
    this.source = value;
    if (decodeMode === "pending") return;
    queueMicrotask(() => {
      if (decodeMode === "error") this.onerror?.(new Event("error"));
      else this.onload?.(new Event("load"));
    });
  }

  removeAttribute = vi.fn((name: string) => { if (name === "src") this.source = ""; });
}

function photo(type = "image/jpeg", name = "照片.jpeg") {
  return new File(["original-photo"], name, { type, lastModified: 1_700_000_000_000 });
}

beforeEach(() => {
  decodedWidth = 6000;
  decodedHeight = 4000;
  decodeMode = "load";
  encodeMode = "jpeg";
  noContext = false;
  images = [];
  canvases = [];
  encodings = [];
  context = { fillStyle: "", imageSmoothingEnabled: false, imageSmoothingQuality: "", fillRect: vi.fn(), drawImage: vi.fn() };
  createObjectURL.mockReset().mockReturnValue("blob:offline-photo");
  revokeObjectURL.mockReset();
  vi.stubGlobal("Image", MockImage);
  const NativeURL = URL;
  vi.stubGlobal("URL", class extends NativeURL {
    static createObjectURL = createObjectURL;
    static revokeObjectURL = revokeObjectURL;
  });
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (this: HTMLCanvasElement) {
    canvases.push(this);
    return noContext ? null : context as unknown as CanvasRenderingContext2D;
  });
  vi.spyOn(HTMLCanvasElement.prototype, "toBlob").mockImplementation(function (this: HTMLCanvasElement, complete, type, quality) {
    encodings.push({ width: this.width, height: this.height, type, quality: quality as number, complete });
    if (encodeMode === "pending") return;
    const blob = encodeMode === "null" ? null : new Blob(encodeMode === "empty" ? [] : ["encoded-photo"], { type: encodeMode === "wrong-type" ? "image/png" : "image/jpeg" });
    queueMicrotask(() => complete(blob));
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("手机照片压缩", () => {
  it.each([
    { width: 6000, height: 4000, targetWidth: 2560, targetHeight: 1707 },
    { width: 4000, height: 6000, targetWidth: 1707, targetHeight: 2560 },
    { width: 800, height: 600, targetWidth: 800, targetHeight: 600 },
    { width: 1, height: 6000, targetWidth: 1, targetHeight: 2560 },
  ])("按浏览器定向后的 $width × $height 缩放且不放大小图", async ({ width, height, targetWidth, targetHeight }) => {
    decodedWidth = width;
    decodedHeight = height;
    const original = photo();
    const result = await compressPhonePhoto(original);
    expect(encodings[0]).toMatchObject({ width: targetWidth, height: targetHeight, type: "image/jpeg", quality: 0.88 });
    expect(context.drawImage).toHaveBeenCalledWith(images[0], 0, 0, targetWidth, targetHeight);
    expect(result).not.toBe(original);
    expect(result.name).toBe("照片.jpg");
    expect(result.type).toBe("image/jpeg");
    expect(result.lastModified).toBe(original.lastModified);
    expect(original.name).toBe("照片.jpeg");
    expect(createObjectURL).toHaveBeenCalledOnce();
    expect(createObjectURL).toHaveBeenCalledWith(original);
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:offline-photo");
    expect(images[0].src).toBe("");
    expect(images[0].onload).toBeNull();
    expect(images[0].onerror).toBeNull();
    expect(canvases[0].width).toBe(0);
    expect(canvases[0].height).toBe(0);
  });

  it("透明输入先铺白底再画照片，输出统一 JPEG", async () => {
    const result = await compressPhonePhoto(photo("image/png", "透明照片.png"));
    expect(context.fillStyle).toBe("#ffffff");
    expect(context.fillRect).toHaveBeenCalledWith(0, 0, 2560, 1707);
    expect(context.fillRect.mock.invocationCallOrder[0]).toBeLessThan(context.drawImage.mock.invocationCallOrder[0]);
    expect(result.type).toBe("image/jpeg");
    expect(result.name).toBe("透明照片.jpg");
  });

  it("可被浏览器解码的 HEIC 可以转成 JPEG，不按输入 MIME 提前拒绝", async () => {
    const input = photo("image/heic", "手机照片.HEIC");
    const result = await compressPhonePhoto(input);
    expect(createObjectURL).toHaveBeenCalledWith(input);
    expect(context.drawImage).toHaveBeenCalledOnce();
    expect(result.name).toBe("手机照片.jpg");
    expect(result.type).toBe("image/jpeg");
    expect(input.type).toBe("image/heic");
  });

  it("不能解码时明确提示重新选择并释放解码资源", async () => {
    decodeMode = "error";
    await expect(compressPhonePhoto(photo("image/heic", "无法识别.HEIC"))).rejects.toThrow("浏览器无法读取这张照片，请重新拍摄或选择 JPEG、PNG、WebP 照片。");
    expect(encodings).toHaveLength(0);
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:offline-photo");
    expect(images[0].src).toBe("");
    expect(images[0].onload).toBeNull();
    expect(images[0].onerror).toBeNull();
  });

  it("解码尺寸无效时不创建巨大或空画布", async () => {
    decodedWidth = 0;
    await expect(compressPhonePhoto(photo())).rejects.toThrow("照片尺寸无效");
    expect(canvases).toHaveLength(0);
    expect(revokeObjectURL).toHaveBeenCalledOnce();
  });

  it("无法创建画布上下文时返回中文错误并清理画布", async () => {
    noContext = true;
    await expect(compressPhonePhoto(photo())).rejects.toThrow("当前浏览器无法处理照片");
    expect(encodings).toHaveLength(0);
    expect(revokeObjectURL).toHaveBeenCalledOnce();
    expect(canvases[0].width).toBe(0);
    expect(canvases[0].height).toBe(0);
  });

  it.each(["null", "empty", "wrong-type"] as const)("编码结果为 %s 时不伪装成成功 JPEG", async (mode) => {
    encodeMode = mode;
    await expect(compressPhonePhoto(photo())).rejects.toThrow(mode === "wrong-type" ? "当前浏览器无法生成 JPEG 照片" : "照片压缩失败");
    expect(revokeObjectURL).toHaveBeenCalledOnce();
    expect(canvases[0].width).toBe(0);
    expect(canvases[0].height).toBe(0);
  });

  it("绘制抛出异常也会返回中文错误并释放所有资源", async () => {
    context.drawImage.mockImplementation(() => { throw new DOMException("Draw failed", "InvalidStateError"); });
    await expect(compressPhonePhoto(photo())).rejects.toThrow("照片压缩失败，请重新拍摄或选择其他照片。");
    expect(encodings).toHaveLength(0);
    expect(revokeObjectURL).toHaveBeenCalledOnce();
    expect(canvases[0].width).toBe(0);
  });

  it("预先取消不分配图片或画布", async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(compressPhonePhoto(photo(), controller.signal)).rejects.toMatchObject({ name: "AbortError", message: "已取消照片处理" });
    expect(images).toHaveLength(0);
    expect(canvases).toHaveLength(0);
    expect(createObjectURL).not.toHaveBeenCalled();
  });

  it("解码阶段取消会立即释放 URL，迟到的 load 不会启动编码", async () => {
    decodeMode = "pending";
    const controller = new AbortController();
    const processing = compressPhonePhoto(photo(), controller.signal);
    const lateLoad = images[0].onload!;
    controller.abort();
    await expect(processing).rejects.toMatchObject({ name: "AbortError" });
    lateLoad(new Event("load"));
    await Promise.resolve();
    expect(encodings).toHaveLength(0);
    expect(canvases).toHaveLength(0);
    expect(revokeObjectURL).toHaveBeenCalledOnce();
    expect(images[0].src).toBe("");
  });

  it("编码阶段取消会释放画布，迟到的 JPEG 回调不改变取消结果", async () => {
    encodeMode = "pending";
    const controller = new AbortController();
    const processing = compressPhonePhoto(photo(), controller.signal);
    await vi.waitFor(() => expect(encodings).toHaveLength(1));
    expect(revokeObjectURL).toHaveBeenCalledOnce();
    const lateEncode = encodings[0].complete;
    controller.abort();
    await expect(processing).rejects.toMatchObject({ name: "AbortError" });
    lateEncode(new Blob(["late-jpeg"], { type: "image/jpeg" }));
    await Promise.resolve();
    expect(canvases[0].width).toBe(0);
    expect(canvases[0].height).toBe(0);
    expect(revokeObjectURL).toHaveBeenCalledOnce();
  });
});
