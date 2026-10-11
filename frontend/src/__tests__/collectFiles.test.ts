// @vitest-environment jsdom
import { describe, expect, it, vi } from "vitest";
import { collectDroppedFiles, collectSelectedFiles, type CollectionIssue, type SelectedFile } from "../uploads/collectFiles";

function image(name: string, relativePath = ""): File {
  const file = new File(["offline-image"], name, { type: "image/png" });
  Object.defineProperty(file, "webkitRelativePath", { value: relativePath });
  return file;
}

function fileEntry(file: File): FileSystemFileEntry {
  return {
    name: file.name, fullPath: `/${file.name}`, isFile: true, isDirectory: false,
    file: vi.fn((success: (file: File) => void) => queueMicrotask(() => success(file))),
  } as unknown as FileSystemFileEntry;
}

function directory(name: string, batches: Array<FileSystemEntry[] | DOMException>) {
  let index = 0;
  const readEntries = vi.fn((success: (entries: FileSystemEntry[]) => void, failure?: (error: DOMException) => void) => {
    const batch = batches[index++] ?? [];
    queueMicrotask(() => {
      if (batch instanceof DOMException) failure?.(batch);
      else success(batch);
    });
  });
  const createReader = vi.fn(() => ({ readEntries }));
  const entry = { name, fullPath: `/${name}`, isFile: false, isDirectory: true, createReader } as unknown as FileSystemDirectoryEntry;
  return { entry, readEntries, createReader };
}

function entryItem(entry: FileSystemEntry): Partial<DataTransferItem> {
  return { kind: "file", webkitGetAsEntry: vi.fn(() => entry), getAsFile: vi.fn(() => null) };
}

function transfer(items: Partial<DataTransferItem>[], files: File[] = []): DataTransfer {
  return { items, files } as unknown as DataTransfer;
}

function fileList(files: File[]): FileList {
  return Object.assign({ length: files.length, item: (index: number) => files[index] ?? null }, files) as unknown as FileList;
}

describe("文件收集", () => {
  it("递归读取目录的所有批次直到空批次，保留根目录和同名文件的路径", async () => {
    const first = image("标签.png");
    const second = image("标签.png");
    const common = image("通用.png");
    const folderA = directory("A", [[fileEntry(first)], []]);
    const folderB = directory("B", [[fileEntry(second)], []]);
    const empty = directory("空目录", [[]]);
    const root = directory("照片", [[folderA.entry, empty.entry], [folderB.entry], [fileEntry(common)], []]);
    const received: SelectedFile[] = [];
    const summary = await collectDroppedFiles(transfer([entryItem(root.entry)]), { onFile: (selected) => received.push(selected) });

    expect(received.map((selected) => selected.relativePath)).toEqual(["照片/A/标签.png", "照片/B/标签.png", "照片/通用.png"]);
    expect(received.map((selected) => selected.file)).toEqual([first, second, common]);
    expect(summary).toEqual({ fileCount: 3, failedEntryCount: 0 });
    expect(root.createReader).toHaveBeenCalledOnce();
    expect(root.readEntries).toHaveBeenCalledTimes(4);
    expect(empty.readEntries).toHaveBeenCalledOnce();
  });

  it("目录包含超过一批的 201 个文件时不会截断", async () => {
    const entries = Array.from({ length: 201 }, (_, index) => fileEntry(image(`照片-${index}.png`)));
    const root = directory("批量", [entries.slice(0, 100), entries.slice(100, 200), entries.slice(200), []]);
    const onFile = vi.fn();
    const summary = await collectDroppedFiles(transfer([entryItem(root.entry)]), { onFile });
    expect(summary.fileCount).toBe(201);
    expect(onFile).toHaveBeenCalledTimes(201);
    expect(onFile.mock.calls[200][0].relativePath).toBe("批量/照片-200.png");
    expect(root.readEntries).toHaveBeenCalledTimes(4);
  });

  it("在 drop 事件结束前同步捕获所有根 entry", async () => {
    let eventActive = true;
    const entries = [fileEntry(image("一.png")), fileEntry(image("二.png"))];
    const items = entries.map((entry) => ({
      kind: "file",
      webkitGetAsEntry: vi.fn(() => {
        if (!eventActive) throw new DOMException("拖放数据已受保护", "SecurityError");
        return entry;
      }),
      getAsFile: vi.fn(() => null),
    }));
    const onFile = vi.fn();
    const collecting = collectDroppedFiles(transfer(items), { onFile });
    expect(items[0].webkitGetAsEntry).toHaveBeenCalledOnce();
    expect(items[1].webkitGetAsEntry).toHaveBeenCalledOnce();
    eventActive = false;
    await expect(collecting).resolves.toEqual({ fileCount: 2, failedEntryCount: 0 });
    expect(onFile).toHaveBeenCalledTimes(2);
  });

  it.each(["数组", "FileList"])("选择文件的%s保留 webkitdirectory 路径及重复文件名", async (kind) => {
    const files = [image("同名.png", "目录 A/同名.png"), image("同名.png", "目录 B/同名.png"), image("普通.png")];
    const received: SelectedFile[] = [];
    const summary = await collectSelectedFiles(kind === "数组" ? files : fileList(files), { onFile: (selected) => received.push(selected) });
    expect(received.map((selected) => selected.relativePath)).toEqual(["目录 A/同名.png", "目录 B/同名.png", "普通.png"]);
    expect(received.map((selected) => selected.file)).toEqual(files);
    expect(summary).toEqual({ fileCount: 3, failedEntryCount: 0 });
  });

  it("浏览器没有 entry 方法时使用 DataTransfer.files，不按同名去重", async () => {
    const files = [image("同名.png"), image("同名.png")];
    const getAsFile = vi.fn(() => files[0]);
    const onFile = vi.fn();
    const summary = await collectDroppedFiles(transfer([{ kind: "file", getAsFile }, { kind: "string" }], files), { onFile });
    expect(summary).toEqual({ fileCount: 2, failedEntryCount: 0 });
    expect(onFile.mock.calls.map(([selected]) => selected.file)).toEqual(files);
    expect(getAsFile).not.toHaveBeenCalled();
  });

  it.each(["返回空", "抛异常"])("entry 方法%s且无法 getAsFile 时仍可降级 files", async (kind) => {
    const file = image("后备.png");
    const item = {
      kind: "file", getAsFile: () => null,
      webkitGetAsEntry: () => {
        if (kind === "抛异常") throw new DOMException("不可访问", "SecurityError");
        return null;
      },
    };
    const onFile = vi.fn();
    const onIssue = vi.fn();
    await expect(collectDroppedFiles(transfer([item], [file]), { onFile, onIssue })).resolves.toEqual({ fileCount: 1, failedEntryCount: 0 });
    expect(onFile).toHaveBeenCalledWith({ file, relativePath: "后备.png" });
    expect(onIssue).not.toHaveBeenCalled();
  });

  it("目录 entry 与普通文件混合时逐项降级，避免再次枚举 files 造成重复", async () => {
    const nested = image("目录内.png");
    const plain = image("单独.png");
    const root = directory("照片", [[fileEntry(nested)], []]);
    const received: SelectedFile[] = [];
    await expect(collectDroppedFiles(transfer([
      entryItem(root.entry), { kind: "file", getAsFile: () => plain },
    ], [nested, plain]), { onFile: (selected) => received.push(selected) })).resolves.toEqual({ fileCount: 2, failedEntryCount: 0 });
    expect(received.map((selected) => selected.relativePath)).toEqual(["照片/目录内.png", "单独.png"]);
  });

  it("文件和目录读取失败会报告路径，并继续剩余文件和其他根目录", async () => {
    const broken = {
      name: "损坏.png", isFile: true, isDirectory: false,
      file: (_: unknown, failure: (error: DOMException) => void) => failure(new DOMException("无法读取", "NotReadableError")),
    } as unknown as FileSystemFileEntry;
    const available = image("可读.png");
    const other = image("另一根.png");
    const root = directory("部分可读", [[broken, fileEntry(available)], new DOMException("无法继续读取目录", "NotReadableError")]);
    const received: SelectedFile[] = [];
    const issues: CollectionIssue[] = [];
    const summary = await collectDroppedFiles(transfer([entryItem(root.entry), entryItem(fileEntry(other))]), {
      onFile: (selected) => received.push(selected), onIssue: (issue) => issues.push(issue),
    });
    expect(summary).toEqual({ fileCount: 2, failedEntryCount: 2 });
    expect(received.map((selected) => selected.relativePath)).toEqual(["部分可读/可读.png", "另一根.png"]);
    expect(issues.map((issue) => issue.relativePath)).toEqual(["部分可读/损坏.png", "部分可读"]);
    expect(issues.every((issue) => issue.message.length > 0)).toBe(true);
  });

  it("空选择或纯文本拖放返回空统计", async () => {
    const onFile = vi.fn();
    const onIssue = vi.fn();
    await expect(collectDroppedFiles(transfer([{ kind: "string" }]), { onFile, onIssue })).resolves.toEqual({ fileCount: 0, failedEntryCount: 0 });
    await expect(collectSelectedFiles([], { onFile, onIssue })).resolves.toEqual({ fileCount: 0, failedEntryCount: 0 });
    expect(onFile).not.toHaveBeenCalled();
    expect(onIssue).not.toHaveBeenCalled();
  });

  it("预先取消时不访问拖放数据或交付文件", async () => {
    const controller = new AbortController();
    controller.abort("用户取消");
    const onFile = vi.fn();
    const source = transfer([]);
    const readItems = vi.fn(() => []);
    Object.defineProperty(source, "items", { get: readItems });
    await expect(collectDroppedFiles(source, { signal: controller.signal, onFile })).rejects.toMatchObject({ name: "AbortError" });
    await expect(collectSelectedFiles([image("图片.png")], { signal: controller.signal, onFile })).rejects.toMatchObject({ name: "AbortError" });
    expect(readItems).not.toHaveBeenCalled();
    expect(onFile).not.toHaveBeenCalled();
  });

  it("等待原生目录回调时可取消，迟到回调不会继续读取或交付文件", async () => {
    let finish!: (entries: FileSystemEntry[]) => void;
    const root = {
      name: "慢目录", isFile: false, isDirectory: true,
      createReader: () => ({ readEntries: (success: (entries: FileSystemEntry[]) => void) => { finish = success; } }),
    } as unknown as FileSystemDirectoryEntry;
    const late = fileEntry(image("迟到.png"));
    const controller = new AbortController();
    const onFile = vi.fn();
    const onIssue = vi.fn();
    const collecting = collectDroppedFiles(transfer([entryItem(root)]), { signal: controller.signal, onFile, onIssue });
    controller.abort();
    await expect(collecting).rejects.toMatchObject({ name: "AbortError" });
    finish([late]);
    await Promise.resolve();
    expect(late.file).not.toHaveBeenCalled();
    expect(onFile).not.toHaveBeenCalled();
    expect(onIssue).not.toHaveBeenCalled();
  });

  it("接收首个文件后取消会停止后续交付，并以取消结束", async () => {
    const controller = new AbortController();
    const onFile = vi.fn(() => controller.abort());
    await expect(collectSelectedFiles([image("一.png"), image("二.png")], { signal: controller.signal, onFile })).rejects.toMatchObject({ name: "AbortError" });
    expect(onFile).toHaveBeenCalledOnce();
  });

  it("任务队列的回调异常会传给调用方，不误报为文件读取失败", async () => {
    const consumerError = new Error("队列无法接收文件");
    const onIssue = vi.fn();
    await expect(collectDroppedFiles(transfer([entryItem(fileEntry(image("图片.png")))]), {
      onFile: () => { throw consumerError; }, onIssue,
    })).rejects.toBe(consumerError);
    expect(onIssue).not.toHaveBeenCalled();
  });
});
