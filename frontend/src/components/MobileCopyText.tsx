import { useEffect, useId, useRef, useState } from "react";
import { Alert, Button, Space, Typography } from "antd";
import { CopyOutlined } from "@ant-design/icons";
import { tokens } from "../tokens";

export interface MobileCopyTextProps {
  title: string | null | undefined;
  description: string | null | undefined;
}

type Field = "title" | "description";
interface Feedback extends MobileCopyTextProps {
  field: Field;
  phase: "copying" | "copied" | "manual";
}

export default function MobileCopyText({ title, description }: MobileCopyTextProps) {
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const request = useRef(0);
  const original = useRef<HTMLTextAreaElement>(null);
  const originalId = useId();
  const current = feedback?.title === title && feedback?.description === description ? feedback : null;
  const fieldLabel = current?.field === "title" ? "标题" : "描述";
  const originalText = current?.field === "title" ? title : description;

  useEffect(() => {
    request.current += 1;
    setFeedback(null);
    return () => { request.current += 1; };
  }, [title, description]);

  function selectOriginal() {
    const textarea = original.current;
    if (!textarea) return;
    // 部分手机浏览器要求再次点击才能选中；原文始终可见，也可长按复制。
    try {
      textarea.focus();
      textarea.select();
      textarea.setSelectionRange(0, textarea.value.length);
    } catch {
      // 不把浏览器拒绝程序选中误报为复制成功。
    }
  }

  useEffect(() => {
    if (current?.phase === "manual") selectOriginal();
  }, [current]);

  async function copy(field: Field) {
    const text = field === "title" ? title : description;
    if (!text?.trim()) return;
    const attempt = ++request.current;
    const snapshot = { title, description, field };
    setFeedback({ ...snapshot, phase: "copying" });
    try {
      if (typeof navigator.clipboard?.writeText !== "function") {
        if (attempt === request.current) setFeedback({ ...snapshot, phase: "manual" });
        return;
      }
      // 直接在点击处理内调用，保留手机浏览器要求的用户手势。
      await navigator.clipboard.writeText(text);
      if (attempt === request.current) setFeedback({ ...snapshot, phase: "copied" });
    } catch {
      if (attempt === request.current) setFeedback({ ...snapshot, phase: "manual" });
    }
  }

  return <Space direction="vertical" size="middle" style={{ width: "100%", minWidth: 0 }}>
    <div>
      <Button block size="large" aria-label="复制标题" icon={<CopyOutlined aria-hidden />} style={{ minHeight: 44 }} disabled={!title?.trim()}
        loading={current?.field === "title" && current.phase === "copying"} onClick={() => void copy("title")}>
        复制标题
      </Button>
      {!title?.trim() && <Typography.Text type="secondary">标题待补全</Typography.Text>}
    </div>
    <div>
      <Button block size="large" aria-label="复制描述" icon={<CopyOutlined aria-hidden />} style={{ minHeight: 44 }} disabled={!description?.trim()}
        loading={current?.field === "description" && current.phase === "copying"} onClick={() => void copy("description")}>
        复制描述
      </Button>
      {!description?.trim() && <Typography.Text type="secondary">描述待补全</Typography.Text>}
    </div>
    {current?.phase === "copied" && <div role="status"><Typography.Text type="success">{fieldLabel}已复制</Typography.Text></div>}
    {current?.phase === "manual" && <Space direction="vertical" style={{ width: "100%", minWidth: 0 }}>
      <Alert type="info" showIcon message="自动复制未完成，请长按原文复制，也可先点“全选原文”。" />
      <label htmlFor={originalId}>{fieldLabel}原文</label>
      <textarea id={originalId} ref={original} readOnly value={originalText ?? ""} spellCheck={false}
        rows={current.field === "title" ? 2 : 6}
        style={{ display: "block", width: "100%", boxSizing: "border-box", padding: 12, border: `1px solid ${tokens.color.border}`, borderRadius: 8, font: "inherit", fontSize: 16, resize: "vertical" }} />
      <Button size="large" block style={{ minHeight: 44 }} onClick={selectOriginal}>全选原文</Button>
    </Space>}
  </Space>;
}
