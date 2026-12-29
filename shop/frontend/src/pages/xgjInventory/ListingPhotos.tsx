import { Button, Checkbox, Image, Typography } from "antd";
import type { XgjImageRef } from "../../api/xgj-listings";
import { shopUrl } from "../../deployment";
import { MAX_IMAGES } from "./model";

export function ListingPhotos({ images, product, size }: { images: XgjImageRef[]; product: string; size: number }) {
  if (!images.length) return <Typography.Text type="secondary">暂无商品图片</Typography.Text>;
  return <Image.PreviewGroup items={images.map(({ url }) => shopUrl(url))}>
    <div className="xgj-listing-photos">
      {images.slice(0, 4).map((photo, index) =>
        <Image key={photo.id} src={shopUrl(photo.url)} alt={`${product} 商品图 ${index + 1}`} width={size} height={size} loading="lazy" />)}
      {images.length > 4 && <Typography.Text type="secondary">共 {images.length} 张</Typography.Text>}
    </div>
  </Image.PreviewGroup>;
}

export function ShopImagePicker({
  pool,
  selectedIds,
  product,
  disabled,
  onChange,
}: {
  pool: XgjImageRef[];
  selectedIds: string[];
  product: string;
  disabled: boolean;
  onChange: (ids: string[]) => void;
}) {
  const byId = new Map(pool.map((img) => [img.id, img]));
  const validIds = selectedIds.filter((id) => byId.has(id));
  const staleIds = selectedIds.filter((id) => !byId.has(id));
  if (pool.length <= 1 && staleIds.length === 0) return null;
  const selectedSet = new Set(validIds);
  const ordered = [
    ...validIds.map((id) => byId.get(id)!),
    ...pool.filter((img) => !selectedSet.has(img.id)),
  ];
  const toggle = (id: string) => {
    if (disabled) return;
    if (selectedSet.has(id)) {
      if (validIds.length <= 1) return;
      onChange(validIds.filter((value) => value !== id));
    } else if (validIds.length < MAX_IMAGES) {
      onChange([...validIds, id]);
    }
  };
  const makeCover = (id: string) => {
    if (disabled) return;
    if (!selectedSet.has(id) && validIds.length >= MAX_IMAGES) return;
    const rest = validIds.filter((value) => value !== id);
    onChange([id, ...rest].slice(0, MAX_IMAGES));
  };
  return (
    <div className="xgj-image-picker" aria-label={`${product} 店铺选图`}>
      <div className="xgj-image-picker-head">
        <Typography.Text type="secondary">本账号选图（{validIds.length} / {Math.min(MAX_IMAGES, pool.length)}，首图可切换）</Typography.Text>
        {staleIds.length > 0 && (
          <>
            <Typography.Text type="warning"> · 含 {staleIds.length} 张失效图片</Typography.Text>
            <Button size="small" type="link" disabled={disabled || validIds.length === 0} onClick={() => onChange(validIds)}>
              移除失效图
            </Button>
          </>
        )}
      </div>
      <div className="xgj-image-picker-grid">
        {ordered.map((photo, index) => {
          const order = validIds.indexOf(photo.id);
          const isSelected = order >= 0;
          const coverBlocked = !isSelected && validIds.length >= MAX_IMAGES;
          return (
            <div key={photo.id} className={`xgj-image-picker-item${isSelected ? " is-selected" : ""}`}>
              <img src={shopUrl(photo.url)} alt={`${product} 选图`} width={44} height={44} loading="lazy" />
              <div className="xgj-image-picker-controls">
                <Checkbox
                  aria-label={isSelected ? `移除图片 ${order + 1}` : `加入 ${product} 图片 ${index + 1}`}
                  checked={isSelected}
                  disabled={disabled || (isSelected && validIds.length <= 1) || (!isSelected && validIds.length >= MAX_IMAGES)}
                  onChange={() => toggle(photo.id)}
                >
                  {order === 0 ? "首图" : isSelected ? `图${order + 1}` : "选用"}
                </Checkbox>
                {order !== 0 && (
                  <Button
                    size="small"
                    type="link"
                    disabled={disabled || coverBlocked}
                    onClick={() => makeCover(photo.id)}
                  >
                    设为首图
                  </Button>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
