import { useEffect, useState } from "react";
import { PictureOutlined } from "@ant-design/icons";
import type { PnImage } from "../api/images";
import { shopUrl } from "../deployment";

export default function ImageThumbnail({ image, alt, emptyLabel = "暂无图片" }: { image: PnImage | null; alt: string; emptyLabel?: string }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [image?.thumb_url]);
  const available = image?.thumbnail_status === "ready" && image.thumb_url && !failed;
  const label = !image ? emptyLabel : failed ? "缩略图加载失败" : image.thumbnail_status === "failed" ? "缩略图生成失败" : "缩略图处理中";
  return <div className="image-thumbnail">
    {available ? <img src={shopUrl(image.thumb_url!)} alt={alt} loading="lazy" crossOrigin="anonymous" referrerPolicy="no-referrer" onError={() => setFailed(true)} /> : <span className="thumbnail-placeholder"><PictureOutlined aria-hidden="true" /><span>{label}</span></span>}
  </div>;
}
