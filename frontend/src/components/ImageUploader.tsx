import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { Button, Space, Tag, Typography } from "antd";
import { CameraOutlined, UploadOutlined } from "@ant-design/icons";
import { ApiError } from "../api/client";
import { IMAGE_SELECTION_LIMIT_MESSAGE, MAX_IMAGES_PER_SELECTION } from "../uploads/uploadLimits";
import {
  IMAGE_MIME_TYPES, MAX_IMAGE_BYTES, registerImage, signUpload, uploadToOss,
  type ImageRegistration, type UploadTicket,
} from "../api/images";

export interface ImageUploaderProps {
  pnId: string;
  onRegistered: (result: ImageRegistration) => void;
  disabled?: boolean;
  isDefect?: boolean;
  onBusyChange?: (busy: boolean) => void;
  source?: "phone" | "upload";
  prepareFile?: (file: File, signal?: AbortSignal) => Promise<File>;
  camera?: boolean;
}

type Stage = "queued" | "preparing" | "signing" | "uploading" | "registering" | "done" | "duplicate" | "failed";

interface UploadItem {
  id: number;
  name: string;
  isDefect: boolean;
  stage: Stage;
  uploaded: boolean;
  retryable: boolean;
  restored?: boolean;
  error?: string;
  prepared?: boolean;
}

function statusText(item: UploadItem): string {
  switch (item.stage) {
    case "queued": return item.uploaded ? "等待登记" : "等待上传";
    case "preparing": return "处理照片中";
    case "signing": return "准备中";
    case "uploading": return "上传中";
    case "registering": return "登记中";
    case "done": return item.restored ? "成功，已恢复图片" : "成功";
    case "duplicate": return "重复，该 PN 已有此图";
    case "failed": return item.uploaded ? "登记失败" : "上传失败";
  }
}

function UploadQueue({ pnId, onRegistered, disabled = false, isDefect = false, onBusyChange, source = "upload", prepareFile, camera = false }: ImageUploaderProps) {
  const [items, setItems] = useState<UploadItem[]>([]);
  const [selectionError, setSelectionError] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const cameraInput = useRef<HTMLInputElement>(null);
  const records = useRef(new Map<number, UploadItem>());
  const files = useRef(new Map<number, File>());
  const tickets = useRef(new Map<number, UploadTicket>());
  const pending = useRef<number[]>([]);
  const nextId = useRef(1);
  const running = useRef(false);
  const alive = useRef(true);
  const busy = useRef(false);
  const currentRequest = useRef<AbortController | null>(null);
  const registeredCallback = useRef(onRegistered);
  const busyCallback = useRef(onBusyChange);
  registeredCallback.current = onRegistered;
  busyCallback.current = onBusyChange;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      currentRequest.current?.abort();
      files.current.clear();
      tickets.current.clear();
      records.current.clear();
      pending.current = [];
      if (fileInput.current) fileInput.current.value = "";
      if (cameraInput.current) cameraInput.current.value = "";
      if (busy.current) busyCallback.current?.(false);
      busy.current = false;
    };
  }, []);

  function publish() {
    if (!alive.current) return;
    setItems(Array.from(records.current.values(), (item) => ({ ...item })));
    const isBusy = running.current || pending.current.length > 0;
    if (busy.current !== isBusy) {
      busy.current = isBusy;
      busyCallback.current?.(isBusy);
    }
  }

  async function processItem(item: UploadItem, signal: AbortSignal) {
    let file = files.current.get(item.id);
    let ticket = tickets.current.get(item.id);
    try {
      if (!ticket) {
        if (!file) throw new Error("文件已释放");
        if (prepareFile && !item.prepared) {
          item.stage = "preparing";
          publish();
          file = await prepareFile(file, signal);
          if (signal.aborted || !alive.current) return;
          files.current.set(item.id, file);
          item.prepared = true;
        }
        item.stage = "signing";
        publish();
        ticket = await signUpload({ filename: file.name, bytes: file.size, content_type: file.type, pn_id: pnId }, signal);
        if (signal.aborted || !alive.current) return;
        item.stage = "uploading";
        publish();
        await uploadToOss(file, ticket, signal);
        if (signal.aborted || !alive.current) return;
        tickets.current.set(item.id, ticket);
        files.current.delete(item.id);
        file = undefined;
        item.uploaded = true;
      }

      item.stage = "registering";
      publish();
      const result = await registerImage({ upload_id: ticket.upload_id, pn_id: pnId, source, is_defect: item.isDefect }, signal);
      if (signal.aborted || !alive.current) return;
      tickets.current.delete(item.id);
      item.stage = result.duplicate && !result.restored ? "duplicate" : "done";
      item.restored = result.restored;
      item.retryable = false;
      publish();
      registeredCallback.current(result);
    } catch (error) {
      if (signal.aborted || !alive.current) return;
      const needsNewUpload = item.uploaded && error instanceof ApiError && [400, 409, 410, 413, 422].includes(error.status);
      if (needsNewUpload) tickets.current.delete(item.id);
      item.stage = "failed";
      item.retryable = files.current.has(item.id) || tickets.current.has(item.id);
      const detail = error instanceof ApiError ? error.message : "操作未完成，请检查连接后重试。";
      item.error = item.retryable ? detail : `${detail} 请重新选择这张图片上传。`;
      publish();
    } finally {
      file = undefined;
    }
  }

  async function processQueue() {
    if (running.current || !alive.current) return;
    running.current = true;
    publish();
    try {
      while (pending.current.length > 0 && alive.current) {
        const id = pending.current.shift()!;
        const item = records.current.get(id);
        if (!item) continue;
        const controller = new AbortController();
        currentRequest.current = controller;
        await processItem(item, controller.signal);
        if (currentRequest.current === controller) currentRequest.current = null;
      }
    } finally {
      running.current = false;
      publish();
    }
  }

  function selectFiles(event: ChangeEvent<HTMLInputElement>) {
    const selected = Array.from(event.currentTarget.files ?? []);
    event.currentTarget.value = "";
    if (disabled) return;
    if (selected.length > MAX_IMAGES_PER_SELECTION) { setSelectionError(IMAGE_SELECTION_LIMIT_MESSAGE); return; }
    setSelectionError(null);
    for (const file of selected) {
      const id = nextId.current++;
      let error: string | undefined;
      if (!prepareFile && !IMAGE_MIME_TYPES.some((type) => type === file.type)) error = "仅支持 JPEG、PNG 和 WebP 图片，请重新选择。";
      else if (file.size === 0) error = "图片文件为空，请重新选择。";
      else if (!prepareFile && file.size > MAX_IMAGE_BYTES) error = `单张图片不能超过 ${MAX_IMAGE_BYTES / 1024 / 1024} MB，请重新选择。`;
      const item: UploadItem = { id, name: file.name, isDefect, stage: error ? "failed" : "queued", uploaded: false, retryable: false, error };
      records.current.set(id, item);
      if (!error) {
        files.current.set(id, file);
        pending.current.push(id);
      }
    }
    publish();
    if (pending.current.length > 0) void processQueue();
  }

  function retry(id: number) {
    if (disabled) return;
    const item = records.current.get(id);
    if (!item || item.stage !== "failed" || !item.retryable) return;
    item.stage = "queued";
    item.error = undefined;
    item.retryable = false;
    pending.current.push(id);
    publish();
    void processQueue();
  }

  return (
    <section aria-label="上传图片" style={{ minWidth: 0 }}>
      <Space wrap>
        {camera && <Button type="primary" size="large" icon={<CameraOutlined aria-hidden="true" />} disabled={disabled} onClick={() => cameraInput.current?.click()}>拍下一面</Button>}
        <Button icon={<UploadOutlined aria-hidden="true" />} disabled={disabled} onClick={() => fileInput.current?.click()}>选择图片</Button>
        <Typography.Text type="secondary">{camera ? "每拍一面再点一次，可连续追加；相册每次最多选择 10 张。" : `JPEG、PNG 或 WebP，单张不超过 ${MAX_IMAGE_BYTES / 1024 / 1024} MB，每次最多 10 张，可分次追加。`}</Typography.Text>
      </Space>
      {selectionError && <div className="pn-upload-error" role="alert">{selectionError}</div>}
      <input
        ref={fileInput}
        aria-label="选择上传图片"
        type="file"
        multiple
        accept={prepareFile ? "image/*" : IMAGE_MIME_TYPES.join(",")}
        disabled={disabled}
        onChange={selectFiles}
        style={{ display: "none" }}
      />
      {camera && <input ref={cameraInput} type="file" accept="image/*" capture="environment" aria-label="拍摄下一面" disabled={disabled} onChange={selectFiles} hidden />}
      {items.length > 0 && (
        <ul aria-label="上传队列" style={{ margin: "12px 0 0", padding: 0, listStyle: "none", maxHeight: 360, overflowY: "auto" }}>
          {items.map((item) => (
            <li key={item.id} style={{ padding: "10px 0", borderBottom: "1px solid var(--c-border)", minWidth: 0 }}>
              <div style={{ display: "flex", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                <span style={{ flex: "1 1 160px", minWidth: 0, overflowWrap: "anywhere" }}>{item.name}</span>
                {item.isDefect && <Tag color="orange">瑕疵图</Tag>}
                <span role="status" style={{ color: item.stage === "failed" ? "var(--c-danger)" : "var(--c-text2)" }}>{statusText(item)}</span>
                {item.stage === "failed" && item.retryable && <Button size="small" disabled={disabled} aria-label={`重试 ${item.name}`} onClick={() => retry(item.id)}>重试</Button>}
              </div>
              {item.error && <div role="alert" style={{ marginTop: 4, color: "var(--c-danger)", overflowWrap: "anywhere" }}>{item.error}</div>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function ImageUploader(props: ImageUploaderProps) {
  return <UploadQueue key={props.pnId} {...props} />;
}
