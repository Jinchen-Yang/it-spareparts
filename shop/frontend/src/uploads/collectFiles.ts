export interface SelectedFile {
  file: File;
  relativePath: string;
}

export interface CollectionIssue {
  relativePath: string;
  message: string;
}

export interface CollectionSummary {
  fileCount: number;
  failedEntryCount: number;
}

export interface CollectionOptions {
  signal?: AbortSignal;
  onFile: (selected: SelectedFile) => void;
  onIssue?: (issue: CollectionIssue) => void;
}

type CapturedRoot = { entry: FileSystemEntry } | { file: File } | { issue: CollectionIssue };

function checkAbort(signal?: AbortSignal) {
  if (signal?.aborted) throw new DOMException("已取消文件收集", "AbortError");
}

/** 原生目录 API 无法取消读取；中断后忽略迟到的回调，不再交付文件。 */
function readEntry<T>(start: (success: (value: T) => void, failure: (error: unknown) => void) => void, signal?: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    let settled = false;
    const settle = (done: () => void) => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener("abort", abort);
      done();
    };
    const abort = () => settle(() => reject(new DOMException("已取消文件收集", "AbortError")));
    if (signal?.aborted) { abort(); return; }
    signal?.addEventListener("abort", abort, { once: true });
    try {
      start((value) => settle(() => resolve(value)), (error) => settle(() => reject(error)));
    } catch (error) {
      settle(() => reject(error));
    }
  });
}

function selectedPath(file: File): string {
  return file.webkitRelativePath || file.name;
}

function captureRoots(transfer: DataTransfer): CapturedRoot[] {
  const fileItems = Array.from(transfer.items || []).filter((item) => item.kind === "file");
  const supportsEntries = fileItems.some((item) => typeof item.webkitGetAsEntry === "function");
  if (!supportsEntries) return Array.from(transfer.files, (file) => ({ file }));

  const roots: CapturedRoot[] = fileItems.map((item) => {
    try {
      const entry = typeof item.webkitGetAsEntry === "function" ? item.webkitGetAsEntry() : null;
      if (entry) return { entry };
    } catch {
      // 部分浏览器暴露方法但无法取得 entry，仍尝试普通文件接口。
    }
    try {
      const file = item.getAsFile();
      if (file) return { file };
    } catch {
      // 当前项目不能读取，不影响其他根目录或文件。
    }
    return { issue: { relativePath: "", message: "无法读取拖入的项目，请重新选择文件或文件夹。" } };
  });

  if (roots.every((root) => "issue" in root) && transfer.files.length > 0) {
    return Array.from(transfer.files, (file) => ({ file }));
  }
  return roots;
}

function collector(options: CollectionOptions) {
  const summary: CollectionSummary = { fileCount: 0, failedEntryCount: 0 };

  function report(relativePath: string, message: string) {
    checkAbort(options.signal);
    summary.failedEntryCount += 1;
    options.onIssue?.({ relativePath, message });
    checkAbort(options.signal);
  }

  function deliver(file: File, relativePath: string) {
    checkAbort(options.signal);
    options.onFile({ file, relativePath });
    summary.fileCount += 1;
    checkAbort(options.signal);
  }

  async function visit(entry: FileSystemEntry, relativePath: string): Promise<void> {
    checkAbort(options.signal);
    if (entry.isFile) {
      let file: File;
      try {
        file = await readEntry<File>((success, failure) => (entry as FileSystemFileEntry).file(success, failure), options.signal);
      } catch {
        checkAbort(options.signal);
        report(relativePath, "无法读取文件，请重新选择。");
        return;
      }
      deliver(file, relativePath);
      return;
    }
    if (!entry.isDirectory) {
      report(relativePath, "无法识别此项目，请重新选择文件或文件夹。");
      return;
    }

    let reader: FileSystemDirectoryReader;
    try {
      reader = (entry as FileSystemDirectoryEntry).createReader();
    } catch {
      checkAbort(options.signal);
      report(relativePath, "无法读取文件夹，请重新选择。");
      return;
    }
    while (true) {
      checkAbort(options.signal);
      let entries: FileSystemEntry[];
      try {
        entries = await readEntry<FileSystemEntry[]>((success, failure) => reader.readEntries(success, failure), options.signal);
      } catch {
        checkAbort(options.signal);
        report(relativePath, "无法读取文件夹，请重新选择。");
        return;
      }
      if (entries.length === 0) return;
      for (const child of entries) await visit(child, `${relativePath}/${child.name}`);
    }
  }

  return { summary, deliver, report, visit };
}

/** 必须在 drop 处理函数内直接调用，所有根 entry 在首次 await 前取得。 */
export async function collectDroppedFiles(transfer: DataTransfer, options: CollectionOptions): Promise<CollectionSummary> {
  checkAbort(options.signal);
  const roots: Array<CapturedRoot | undefined> = captureRoots(transfer);
  const collection = collector(options);
  try {
    for (let index = 0; index < roots.length; index += 1) {
      checkAbort(options.signal);
      const root = roots[index]!;
      roots[index] = undefined;
      if ("entry" in root) await collection.visit(root.entry, root.entry.name);
      else if ("file" in root) collection.deliver(root.file, selectedPath(root.file));
      else collection.report(root.issue.relativePath, root.issue.message);
    }
    checkAbort(options.signal);
    return collection.summary;
  } finally {
    roots.length = 0;
  }
}

/** 普通多选和 webkitdirectory 共用入口；文件类型及 PN 匹配由任务队列处理。 */
export async function collectSelectedFiles(files: FileList | File[], options: CollectionOptions): Promise<CollectionSummary> {
  checkAbort(options.signal);
  const collection = collector(options);
  for (let index = 0; index < files.length; index += 1) {
    const file = files[index];
    collection.deliver(file, selectedPath(file));
  }
  checkAbort(options.signal);
  return collection.summary;
}
