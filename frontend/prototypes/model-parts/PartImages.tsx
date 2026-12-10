import { useEffect, useState } from "react";
import type { PoolServices, PartImage } from "./poolServices";
import { Dialog } from "./Editors";

export function usePartImages(ids: string[], load: PoolServices["images"]) {
  const key = JSON.stringify(ids);
  const [attempt, setAttempt] = useState(0);
  const [reply, setReply] = useState<{ key: string; attempt: number; images: Map<string, PartImage>; failed: boolean }>();
  useEffect(() => {
    const requested: string[] = JSON.parse(key);
    if (!load || !requested.length) return;
    const controller = new AbortController();
    void load(requested, controller.signal).then(({ items }) => {
      if (!controller.signal.aborted) setReply({ key, attempt, images: new Map(items.map(item => [item.partId, item])), failed: false });
    }).catch(() => {
      if (!controller.signal.aborted) setReply({ key, attempt, images: new Map(), failed: true });
    });
    return () => controller.abort();
  }, [key, load, attempt]);
  return { reply: reply?.key === key && reply.attempt === attempt ? reply : undefined, retry: () => setAttempt(n => n + 1) };
}

export function PartThumbnail({ pn, image, failed, loaded, retry }: { pn: string; image?: PartImage; failed?: boolean; loaded: boolean; retry: () => void }) {
  const [open, setOpen] = useState(false);
  const [broken, setBroken] = useState("");
  const [originalFailed, setOriginalFailed] = useState(false);
  const thumb = image?.thumbnailUrl;
  const content = thumb && thumb !== broken ? <img alt={pn + " 缩略图"} src={thumb} loading="lazy" onError={() => setBroken(thumb)} /> :
    !loaded ? "加载中" : failed || broken && broken === thumb ? "图片异常" : image?.imageUrl ? "查看图片" : "暂无图片";
  return <span className="pn-thumb">{image?.imageUrl ? <button type="button" aria-label={"查看 " + pn + " 原图"} onClick={() => { setOriginalFailed(false); setOpen(true); }}>{content}</button> :
    failed || (thumb && broken === thumb) ? <button type="button" onClick={() => { setBroken(""); retry(); }}>重新载图</button> : content}
    {open && image?.imageUrl && <Dialog title={pn + " 图片"} onClose={() => setOpen(false)} wide>
      <div className="ppe-body">{originalFailed ? <p role="alert">原图暂时无法显示。<button className="btn" onClick={() => { setOpen(false); retry(); }}>重新载图</button></p> :
        <img className="pn-original" src={image.imageUrl} alt={pn + " 原图"} onError={() => setOriginalFailed(true)} />}</div></Dialog>}</span>;
}
