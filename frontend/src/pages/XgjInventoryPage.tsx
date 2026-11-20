import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Card, Empty, Image, Input, InputNumber, Modal, Pagination, Select, Spin, Tabs, Tag, Typography } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import { delistXgjInventory, listXgjCategories, listXgjInventory, listXgjStoreListings, publishXgjInventory, type XgjDelistInput, type XgjInventoryItem, type XgjListingInput } from "../api/xgj-listings";
import { usePageCache } from "../cache/PageCache";
import "./XgjInventoryPage.css";

const PAGE_SIZE = 20;
const MAX_QUANTITY = 399960;
const MAX_PRICE_CENTS = 100_000_000;
const inventoryKey = ["xgj-inventory"];
const status: Record<XgjInventoryItem["state"], { label: string; color?: string }> = {
  unlisted: { label: "未上架" },
  queued: { label: "等待执行", color: "blue" },
  running: { label: "执行中", color: "blue" },
  published: { label: "在售", color: "green" },
  offline: { label: "已下架" },
  failed: { label: "操作失败", color: "red" },
  needs_review: { label: "需核对闲鱼状态", color: "orange" },
  legacy: { label: "历史挂牌", color: "orange" },
};

interface CategoryOption { label: string; value: string }

type ListingValues = {
  quantity: number | null;
  price: number | null;
  categoryId: string | null;
};

type ListingDraft = ListingValues & {
  baseRevision: XgjInventoryItem["listing_revision"];
  baseMode: XgjInventoryItem["publish_mode"];
  baseQuantity: number | null;
  basePrice: number | null;
};

type ListingConfirmation = {
  skuId: string;
  pn: string;
  title: string;
  label: string;
  description?: string;
} & (
  | { action: "publish"; input: XgjListingInput }
  | { action: "delist"; input: XgjDelistInput }
);

function ListingRow({ item, enabled, categories, refresh }: {
  item: XgjInventoryItem;
  enabled: boolean;
  categories: CategoryOption[];
  refresh: () => Promise<void>;
}) {
  const [draft, setDraft] = useState<ListingDraft>();
  const [busy, setBusy] = useState(false);
  const [confirmation, setConfirmation] = useState<ListingConfirmation>();
  const [feedback, setFeedback] = useState<{ type: "error" | "success"; text: string }>();
  const mutation = useRef<AbortController | null>(null);
  useEffect(() => () => mutation.current?.abort(), []);

  const quantity = draft ? draft.quantity : item.quantity ?? Math.min(1, item.stock);
  const price = draft ? draft.price : item.price == null ? null : item.price / 100;
  const category = draft ? draft.categoryId : item.category_id;
  const mode = draft ? draft.baseMode : item.publish_mode;
  const draftConflict = draft !== undefined && draft.baseRevision !== item.listing_revision;
  const cents = price == null ? 0 : Math.round(price * 100);
  const maxQuantity = Math.min(item.stock, MAX_QUANTITY);
  const modifying = mode === "update";
  const priceOnly = modifying &&
    quantity === (draft ? draft.baseQuantity : item.quantity) &&
    cents !== (draft ? draft.basePrice : item.price);
  const validQuantity = quantity != null && Number.isSafeInteger(quantity) && quantity >= 1 && (quantity <= maxQuantity || priceOnly);
  const validPrice = Number.isSafeInteger(cents) && cents >= 1 && cents <= MAX_PRICE_CENTS;
  const validCategory = item.category_locked ? Boolean(category) : categories.some(({ value }) => value === category);
  const locked = ["queued", "running", "legacy", "needs_review"].includes(item.state);
  const publishLabel = modifying ? "更新挂牌" : mode === "relist" ? "重新上架" : "上架";
  const canPublish = enabled && !busy && !locked && !draftConflict && !item.legacy_conflict && validQuantity && validPrice && validCategory && (item.category_locked || item.images.length > 0);
  const currentStatus = status[item.state];

  function editDraft(change: Partial<ListingValues>) {
    if (draftConflict) return;
    setDraft((current) => ({
      ...(current ?? {
        baseRevision: item.listing_revision,
        baseMode: item.publish_mode,
        baseQuantity: item.quantity,
        basePrice: item.price,
        quantity,
        price,
        categoryId: category,
      }),
      ...change,
    }));
  }

  function confirmPublish() {
    if (!canPublish || quantity == null || !category) return;
    setConfirmation({
      action: "publish",
      skuId: item.sku_id,
      pn: item.pn,
      title: modifying ? "确认更新闲鱼挂牌？" : `确认将该商品${publishLabel}到闲鱼？`,
      label: `确认${publishLabel}`,
      description: priceOnly ? `新单价 ¥ ${(cents / 100).toFixed(2)} / 件` : `${quantity} 件 · ¥ ${(cents / 100).toFixed(2)} / 件`,
      input: {
        quantity,
        price: cents,
        category_id: category,
        mode,
        expected_revision: draft ? draft.baseRevision : item.listing_revision,
      },
    });
  }

  function confirmDelist() {
    if (draftConflict || !item.listing_revision) return;
    setConfirmation({
      action: "delist",
      skuId: item.sku_id,
      pn: item.pn,
      title: "确认从闲鱼下架？",
      label: "确认下架",
      input: { expected_revision: item.listing_revision },
    });
  }

  async function submit(operation: ListingConfirmation) {
    if (!enabled || mutation.current) return;
    const controller = new AbortController();
    mutation.current = controller;
    setConfirmation(undefined);
    setBusy(true);
    setFeedback(undefined);
    try {
      if (operation.action === "publish") {
        await publishXgjInventory(operation.skuId, operation.input, controller.signal);
      } else {
        await delistXgjInventory(operation.skuId, operation.input, controller.signal);
      }
      if (controller.signal.aborted) return;
      setFeedback({ type: "success", text: "任务已提交" });
      await refresh();
      if (!controller.signal.aborted) setDraft(undefined);
    } catch (error) {
      if (controller.signal.aborted) return;
      setFeedback({ type: "error", text: error instanceof Error ? error.message : "操作未完成，请刷新后重试" });
      await refresh();
    } finally {
      if (!controller.signal.aborted) setBusy(false);
      mutation.current = null;
    }
  }

  const missingPhotos = item.images.length === 0;

  return (
    <article className="xgj-listing" aria-label={`${item.pn} ${item.quality === "good" ? "好件" : "坏件"}`}>
      <div className="xgj-listing-product">
        <div>
          <Link className="xgj-listing-pn" to={`/pn/${encodeURIComponent(item.pn_id)}?grade=${item.quality}`}>{item.pn}</Link>
          <Tag>{item.quality === "good" ? "好件" : "坏件"}</Tag>
        </div>
        <Typography.Paragraph type="secondary">{item.description || "暂无描述"}</Typography.Paragraph>
        {missingPhotos ? <Typography.Text type="secondary">暂无商品图片</Typography.Text> :
          <Image.PreviewGroup items={item.images.map(({ url }) => url)}>
            <div className="xgj-listing-photos">
              {item.images.slice(0, 4).map((photo, index) =>
                <Image key={photo.id} src={photo.url} alt={`${item.pn} 商品图 ${index + 1}`} width={48} height={48} loading="lazy" />)}
              {item.images.length > 4 && <Typography.Text type="secondary">共 {item.images.length} 张</Typography.Text>}
            </div>
          </Image.PreviewGroup>}
      </div>
      <div className="xgj-listing-fields">
        <label className="xgj-listing-quantity">
          <span>上架数量 <Typography.Text type="secondary">在手 {item.stock} 件</Typography.Text></span>
          <InputNumber aria-label="上架数量" min={1} max={Math.max(1, maxQuantity)} precision={0} value={quantity}
            disabled={locked || busy || draftConflict || item.stock === 0} onChange={(value) => editDraft({ quantity: value })} />
        </label>
        <label className="xgj-listing-price">
          <span>单价（元）</span>
          <InputNumber aria-label="单价（元）" min={0.01} max={MAX_PRICE_CENTS / 100} precision={2} value={price} placeholder="填写单价"
            disabled={locked || busy || draftConflict} onChange={(value) => editDraft({ price: value })} />
        </label>
        <div className="xgj-listing-category">
          <div>闲鱼类目</div>
          <Select aria-label="闲鱼类目" showSearch optionFilterProp="label" options={categories} value={category ?? undefined}
            placeholder="选择类目" disabled={locked || busy || draftConflict || item.category_locked} onChange={(value) => editDraft({ categoryId: value })} />
        </div>
      </div>
      <div className="xgj-listing-actions">
        <Tag color={currentStatus.color}>{currentStatus.label}</Tag>
        {!locked && <div className="xgj-listing-buttons">
          <Button type="primary" disabled={!canPublish} onClick={confirmPublish}>{publishLabel}</Button>
          {item.state === "published" && <Button danger disabled={!enabled || busy || draftConflict || !item.listing_revision} onClick={confirmDelist}>
            下架
          </Button>}
        </div>}
        {draftConflict && <>
          <Typography.Text role="alert" type="warning">挂牌已变化。载入最新值后可重新编辑，当前草稿会被替换。</Typography.Text>
          <Button disabled={busy} onClick={() => {
            setDraft(undefined);
            setFeedback(undefined);
          }}>载入最新值</Button>
        </>}
        {item.error && <Typography.Text type="danger">{item.error}</Typography.Text>}
        {feedback && <Typography.Text role={feedback.type === "error" ? "alert" : "status"}
          type={feedback.type === "error" ? "danger" : "secondary"}>{feedback.text}</Typography.Text>}
      </div>
      {confirmation && <Modal open title={confirmation.title} okText={confirmation.label} cancelText="取消"
        onCancel={() => setConfirmation(undefined)} onOk={() => submit(confirmation)}
        okButtonProps={{ disabled: !enabled || busy, danger: confirmation.action === "delist" }}>
        <Typography.Paragraph strong>{confirmation.pn}</Typography.Paragraph>
        {confirmation.description && <Typography.Text>{confirmation.description}</Typography.Text>}
      </Modal>}
    </article>
  );
}

function StoreListings({ active }: { active: boolean }) {
  const cache = usePageCache();
  const [page, setPage] = useState(1);
  const listings = useQuery({
    queryKey: ["xgj-store-listings", page],
    queryFn: ({ signal }) => listXgjStoreListings(page, PAGE_SIZE, signal),
    enabled: active,
    refetchOnWindowFocus: false,
    retry: false,
  }, cache);

  return (
    <>
      <div className="xgj-listing-toolbar xgj-store-toolbar">
        {listings.data && <Typography.Text strong>{listings.data.shop} · 在售 {listings.data.total} 件商品</Typography.Text>}
        <Button loading={listings.isFetching} onClick={() => { void listings.refetch(); }}>刷新在售</Button>
      </div>
      {listings.isError && <Alert type="error" showIcon message={listings.error.message} />}
      {listings.isPending && <div className="xgj-listing-empty"><Spin aria-label="正在读取店铺在售商品" /></div>}
      {listings.isSuccess && !listings.data.items.length && <Empty description="店铺暂无在售商品" />}
      <div className="xgj-store-listings">
        {listings.data?.items.map((item) => (
          <article key={item.product_id} className="xgj-store-item">
            {item.image_url && <Image src={item.image_url} width={64} height={64} alt={item.title} loading="lazy" referrerPolicy="no-referrer" />}
            <div className="xgj-store-item-text">
              <Typography.Text strong>{item.title}</Typography.Text>
              <Typography.Text type="secondary">闲鱼商品 ID {item.item_id ?? "暂无"}</Typography.Text>
            </div>
            <div className="xgj-store-item-details">
              <Typography.Text strong>{item.price == null ? "暂无标价" : `¥ ${(item.price / 100).toFixed(2)}`}</Typography.Text>
              <Typography.Text type="secondary">{item.quantity == null ? "库存未知" : `库存 ${item.quantity} 件`}</Typography.Text>
            </div>
          </article>
        ))}
      </div>
      {(listings.data?.total ?? 0) > PAGE_SIZE && <Pagination
        current={page} pageSize={PAGE_SIZE} total={listings.data?.total} showSizeChanger={false} onChange={setPage}
      />}
    </>
  );
}

function InventoryListings({ active }: { active: boolean }) {
  const cache = usePageCache();
  const [search, setSearch] = useState({ q: "", page: 1 });
  const listing = useQuery({
    queryKey: [...inventoryKey, search],
    queryFn: ({ signal }) => listXgjInventory(search.q, search.page, PAGE_SIZE, signal),
    enabled: active,
    refetchOnMount: "always",
    refetchInterval: (query) => query.state.data?.items.some(({ state }) => state === "queued" || state === "running") ? 3_000 : 15_000,
  }, cache);
  const categories = useQuery({ queryKey: ["xgj-categories"], queryFn: ({ signal }) => listXgjCategories(signal), staleTime: 60_000, enabled: active }, cache);
  const options = useMemo(() => categories.data?.items.map(({ id, name }) => ({ value: id, label: name })) ?? [], [categories.data]);
  async function refresh() {
    await cache.cancelQueries({ queryKey: inventoryKey });
    await cache.invalidateQueries({ queryKey: inventoryKey });
  }
  const items = listing.data?.items ?? [];
  const total = listing.data?.total ?? 0;

  return (
    <>
      <div className="xgj-listing-toolbar">
        <Input.Search aria-label="搜索库存" placeholder="搜索 PN 或描述" allowClear maxLength={120}
          onSearch={(value) => setSearch({ q: value.trim(), page: 1 })} />
        <Button onClick={() => { void refresh(); void categories.refetch(); }}>刷新</Button>
      </div>
      {listing.data?.enabled === false && <Alert type="warning" showIcon message="闲管家上架服务尚未启用" />}
      {categories.isError && <Alert type="error" showIcon message="闲鱼类目加载失败，请刷新重试" />}
      {categories.isSuccess && !options.length && <Alert type="warning" showIcon message="暂无可选闲鱼类目" />}
      {listing.isError && <Alert type="error" showIcon message={listing.error.message} />}
      {listing.isPending && <div className="xgj-listing-empty"><Spin aria-label="正在加载库存" /></div>}
      {listing.isSuccess && !items.length && <Empty description="没有符合条件的库存" />}
      <div className="xgj-listing-results">
        {items.map((item) => <ListingRow key={item.sku_id} item={item} categories={options}
          enabled={listing.data?.enabled === true && !listing.isError} refresh={refresh} />)}
      </div>
      {total > PAGE_SIZE && <Pagination current={search.page} pageSize={PAGE_SIZE} total={total}
        showSizeChanger={false} onChange={(page) => setSearch((current) => ({ ...current, page }))} />}
    </>
  );
}

export default function XgjInventoryPage() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") === "store" ? "store" : "inventory";
  return (
    <Card title="库存上架" className="xgj-inventory">
      <Tabs activeKey={active} onChange={(tab) => {
        const next = new URLSearchParams(params);
        if (tab === "store") next.set("tab", tab);
        else next.delete("tab");
        setParams(next);
      }} items={[
        { key: "inventory", label: "商城库存", children: <InventoryListings active={active === "inventory"} /> },
        { key: "store", label: "店铺在售", children: <StoreListings active={active === "store"} /> },
      ]} />
    </Card>
  );
}
