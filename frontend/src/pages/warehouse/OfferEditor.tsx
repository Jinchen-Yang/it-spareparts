import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Drawer, Input, Modal, Spin, Tag } from "antd";
import { Link } from "react-router-dom";
import { ApiError, getPn, updatePn, updateWarehouseOffer, type Pn, type Sku, type WarehouseSku } from "../../api";
import { rememberProduct, usePageCache } from "../../cache/PageCache";
import ImageThumbnail from "../../components/ImageThumbnail";
import { copyStatus, gradeLabel, message, money, parsePrice, type WarehouseSelection } from "./stock";

type Props = WarehouseSelection & { onClose: () => void; reload: () => Promise<WarehouseSku> };

export function OfferEditor(props: Props) {
  const { item, sku, onClose } = props;
  const details = useQuery({
    queryKey: ["warehouse-editor", item.pn_id], queryFn: ({ signal }) => getPn(item.pn_id, signal),
    gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
  }, usePageCache());
  const copy = details.data?.skus.find((s) => s.id === sku.sku_id);
  const title = `${item.pn} · ${gradeLabel[sku.grade]}资料与售价`;
  if (details.data && copy) return <EditForm {...props} title={title} initial={details.data} copy={copy} />;
  return <Drawer open title={title} width={560} onClose={onClose}>
    {details.isPending ? <Spin /> : <Alert type="error" message={details.isError ? message(details.error) : "此档资料缺失，请检查 PN。"} />}
  </Drawer>;
}

function EditForm({ item, sku, onClose, reload, title, initial, copy }: Props & { initial: Pn; title: string; copy: Sku }) {
  const cache = usePageCache();
  const [pn, setPn] = useState(initial);
  const [offer, setOffer] = useState(sku);
  const [headline, setHeadline] = useState(copy.title);
  const [description, setDescription] = useState(copy.description);
  const [price, setPrice] = useState(money(sku.price_cents));
  const [selected, setSelected] = useState(sku.image_ids);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const [conflict, setConflict] = useState(false);
  const [comparing, setComparing] = useState(false);
  const [confirmClose, setConfirmClose] = useState(false);
  const [busy, setBusy] = useState(false);

  const current = pn.skus.find((row) => row.id === sku.sku_id)!;
  const images = (pn.images ?? []).filter((image) => image.status === "gallery" && !image.has_foreign_watermark
    && (!image.is_defect || sku.grade === "bad"));
  const eligible = (id: string) => images.some((image) => image.id === id);
  const invalid = selected.filter((id) => !eligible(id));
  const dirty = headline !== current.title || description !== current.description
    || price !== money(offer.price_cents) || selected.join() !== offer.image_ids.join();

  function close() {
    if (dirty) setConfirmClose(true);
    else onClose();
  }

  async function save(change: "copy" | "offer" | "compare") {
    if (busy) return;
    setSuccess(""); setError(""); setBusy(true);
    try {
      if (change === "copy") {
        if (!headline.trim() || !description.trim()) throw new Error("请补齐本档的标题和描述再确认。");
        const updated = await updatePn(item.pn_id, {
          expected_catalog_revision: pn.catalog_revision,
          skus: [{ grade: sku.grade, title: headline, description }],
        });
        rememberProduct(cache, updated);
        setPn(updated);
        void cache.invalidateQueries({ queryKey: ["warehouse"] });
        void cache.invalidateQueries({ queryKey: ["xgj-inventory"] });
        setSuccess("本档文案已保存。价格和选图需单独保存。");
      } else if (change === "offer") {
        const cents = parsePrice(price);
        if (Number.isNaN(cents)) throw new Error("售价应为 0.01 至 1000000 元，最多两位小数。");
        if (invalid.length) throw new Error("请先移除失效选图。");
        const updated = await updateWarehouseOffer(sku.sku_id, {
          expected_version: offer.offer_version, price_cents: cents, image_ids: selected,
        });
        setOffer(updated); setPrice(money(updated.price_cents)); setSelected(updated.image_ids);
        setSuccess("本档默认售价和选图已保存。文案需单独确认。");
      } else {
        // 先显示最新版本供人工比对，不能在冲突后直接覆盖对方的改动。
        const [latest, next] = await Promise.all([getPn(item.pn_id), reload()]);
        if (!latest.skus.some((s) => s.id === sku.sku_id)) throw new Error("此档资料已变更，请重新打开。");
        setPn(latest); setOffer(next); setConflict(false); setComparing(true);
        setSuccess("已保留本次输入。核对下方最新值后，再保存需要更新的部分。");
      }
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setConflict(true);
      setError(message(e));
    } finally { setBusy(false); }
  }

  return <Drawer open width={560} title={title} onClose={close} maskClosable={false} keyboard={!busy} closable={!busy}
    footer={<div className="wh-form">
      {error && <Alert type="error" message={error} />}
      {success && <Alert type="success" message={success} />}
      {conflict && <Button loading={busy} onClick={() => void save("compare")}>读取最新资料并保留输入</Button>}
      <div className="wh-actions">
        <Button disabled={busy} onClick={close}>关闭</Button>
        <Button type="primary" disabled={busy || conflict} onClick={() => void save("copy")}>确认并保存文案</Button>
        <Button disabled={busy || conflict} onClick={() => void save("offer")}>保存价格和选图</Button>
      </div>
    </div>}>
    <Modal open={confirmClose} onCancel={() => setConfirmClose(false)} onOk={onClose}
      title="放弃尚未保存的修改？" okText="放弃修改" cancelText="继续编辑" />
    <div className="wh-form" onChange={() => setSuccess("")}>
      <div className="wh-toolbar">
        <span className="wh-note">仅修改{gradeLabel[sku.grade]}。已发布商品需另行更新。</span>
        <Link target="_blank" rel="noreferrer" to={`/pn/${item.pn_id}?grade=${sku.grade}`}>PN 资料与图库 ↗</Link>
      </div>
      {comparing && <section className="wh-block">
        <h3>服务器最新值</h3>
        <div className="wh-summary">{current.title}{"\n"}{current.description}</div>
        <div>默认售价 {offer.price_cents === null ? "未定价" : money(offer.price_cents) + " 元"}</div>
        <div>选图 {offer.image_ids.map((id) => {
          const index = images.findIndex((image) => image.id === id);
          return index === -1 ? "已失效" : "图 " + (index + 1);
        }).join("、") || "自动选图"}</div>
      </section>}
      <section className="wh-block">
        <div className="wh-actions"><h3>商品文案</h3><Tag>{copyStatus(current.desc_status)}</Tag></div>
        {pn.listing_copy?.title && <Button disabled={busy} onClick={() => {
          if (!pn.listing_copy) return;
          setSuccess("");
          setHeadline(pn.listing_copy.title);
          setDescription(pn.listing_copy.description);
        }}>套用标准标题和简介</Button>}
        <label className="wh-field">标题
          <Input disabled={busy} maxLength={200} value={headline} onChange={(e) => setHeadline(e.target.value)} />
        </label>
        <label className="wh-field">描述
          <Input.TextArea disabled={busy} rows={6} maxLength={20000} value={description} onChange={(e) => setDescription(e.target.value)} />
        </label>
        <span className="wh-note">标题和简介只写 PN、品牌、品类、规格，末尾写“细节详聊”。库存档位和维修记录留在后台。简介限 5 至 5000 个字符，中文按 2 个字符计算。</span>
      </section>
      <section className="wh-block">
        <label className="wh-field">默认售价（元）
          <Input disabled={busy} inputMode="decimal" placeholder="留空清除默认价" value={price} onChange={(e) => setPrice(e.target.value)} />
        </label>
        <div className="wh-toolbar">
          <h3>商品图 · 已选 {selected.length} / 9</h3>
          <Button disabled={!selected.length || busy} size="small" onClick={() => { setSuccess(""); setSelected([]); }}>恢复自动选图</Button>
        </div>
        <div className="wh-note">按点击顺序上架，第一张为封面。未选时自动从正式图库筛选。{sku.grade === "good" && "好件排除瑕疵图。"}已排除标记他人水印的图片。</div>
        {invalid.length > 0 && <Alert type="warning" message={`${invalid.length} 张选图已失效`}
          action={<Button disabled={busy} onClick={() => setSelected(selected.filter(eligible))}>移除失效选图</Button>} />}
        {!images.length && <Alert type="info" message="暂无可选图。请到 PN 图库上传或核对图片。" />}
        <div className="wh-gallery">
          {images.map((image, i) => {
            const order = selected.indexOf(image.id);
            return <button type="button" key={image.id} aria-pressed={order > -1}
              disabled={busy || (order === -1 && selected.length >= 9)}
              aria-label={`图 ${i + 1}${image.is_defect ? " 瑕疵图" : ""}`}
              onClick={() => {
                setSuccess("");
                setSelected(order === -1 ? [...selected, image.id] : selected.filter((id) => id !== image.id));
              }}>
              <ImageThumbnail image={image} alt={`图 ${i + 1}`} />
              图 {i + 1}{image.is_defect ? " · 瑕疵" : ""}
              {order > -1 && <span>{order === 0 ? "封面" : order + 1}</span>}
            </button>;
          })}
        </div>
      </section>
    </div>
  </Drawer>;
}
