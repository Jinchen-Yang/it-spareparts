import { useEffect, useMemo, useRef, useState, type MutableRefObject } from "react";
import { useQuery, type QueryClient } from "@tanstack/react-query";
import { Alert, Button, Card, Checkbox, Empty, Image, Input, InputNumber, Modal, Pagination, Select, Spin, Tabs, Tag, Typography } from "antd";
import { Link, useSearchParams } from "react-router-dom";
import { delistXgjInventory, listXgjCategories, listXgjInventory, listXgjStoreListings, publishXgjInventory, updateXgjDescription, type XgjDelistInput, type XgjDescriptionInput, type XgjInventoryItem, type XgjListingInput } from "../api/xgj-listings";
import { ApiError } from "../api/client";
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
  description: string;
};

type ListingDraft = ListingValues & {
  baseRevision: XgjInventoryItem["listing_revision"];
  baseMode: XgjInventoryItem["publish_mode"];
  baseQuantity: number | null;
  baseValues: ListingValues;
};

type ListingOperation = {
  skuId: string;
  product: string;
  detail?: string;
} & (
  | { action: "publish"; input: XgjListingInput }
  | { action: "delist"; input: XgjDelistInput }
  | { action: "description"; input: XgjDescriptionInput }
);

type ListingConfirmation = {
  title: string;
  label: string;
  operations: ListingOperation[];
  skipped?: number;
};
type Submission = {
  operation: ListingOperation;
  status: "queued" | "rejected" | "unknown" | "not_sent";
  text: string;
};
type InventorySession = {
  drafts: Record<string, ListingDraft>;
  feedback: Record<string, Submission>;
};

// 草稿跟随登录会话的页面缓存实例，仅保存在内存里。
const inventorySessions = new WeakMap<QueryClient, InventorySession>();

const descriptionMin = 5;
const descriptionMax = 5000;

function normalizedDescription(value: string) {
  return value.replace(/\r\n?/g, "\n").trim();
}

function descriptionLength(value: string) {
  return Array.from(normalizedDescription(value)).reduce((total, char) => total + (char.charCodeAt(0) < 128 ? 1 : 2), 0);
}

function listingDefaults(item: XgjInventoryItem): ListingDraft {
  const description = item.listing_description ?? item.description ?? "";
  const baseValues = {
    quantity: item.quantity ?? Math.min(1, item.stock),
    price: item.price == null ? null : item.price / 100,
    categoryId: item.category_id,
    description,
  };
  return { ...baseValues, baseValues, baseRevision: item.listing_revision, baseMode: item.publish_mode, baseQuantity: item.quantity };
}

function rebaseDraft(item: XgjInventoryItem, draft: ListingDraft, keep: "all" | "publish" | "description") {
  const defaults = listingDefaults(item);
  const keepPriceAndQuantity = keep !== "description";
  return {
    ...defaults,
    quantity: keepPriceAndQuantity && draft.quantity !== draft.baseValues.quantity ? draft.quantity : defaults.quantity,
    price: keepPriceAndQuantity && draft.price !== draft.baseValues.price ? draft.price : defaults.price,
    categoryId: keepPriceAndQuantity && !item.category_locked && draft.categoryId !== draft.baseValues.categoryId ? draft.categoryId : defaults.categoryId,
    description: keep !== "publish" && draft.description !== draft.baseValues.description ? draft.description : defaults.description,
  };
}

function keepEdited(draft: ListingDraft) {
  const { baseValues } = draft;
  if (draft.quantity !== baseValues.quantity || draft.price !== baseValues.price || draft.categoryId !== baseValues.categoryId ||
      draft.description !== baseValues.description) return draft;
}

function settleDraft(item: XgjInventoryItem, draft: ListingDraft, submission: Submission | undefined) {
  if (submission?.status !== "queued" || item.listing_revision === draft.baseRevision ||
      item.error || item.state !== "published" && item.state !== "offline" && item.state !== "unlisted") return draft;
  const operation = submission.operation;
  if (operation.input.expected_revision !== draft.baseRevision) return draft;
  if (operation.action === "description" && item.listing_description === operation.input.description) {
    return keepEdited(rebaseDraft(item, draft, "publish"));
  }
  if (operation.action === "publish" && item.state === "published" && item.price === operation.input.price &&
      item.category_id === operation.input.category_id &&
      (item.quantity === operation.input.quantity || operation.input.mode === "update" && operation.input.quantity === draft.baseQuantity) &&
      (operation.input.description === undefined || item.listing_description === operation.input.description)) {
    return operation.input.mode === "create" ? undefined : keepEdited(rebaseDraft(item, draft, "description"));
  }
  return draft;
}

function listingActions(item: XgjInventoryItem, form: ListingDraft, categoryIds: Set<string>) {
  const conflict = form.baseRevision !== item.listing_revision || form.baseMode !== item.publish_mode;
  const locked = ["queued", "running", "legacy", "needs_review"].includes(item.state);
  const { baseMode: mode, quantity, price, categoryId } = form;
  const cents = price == null ? 0 : Math.round(price * 100);
  const maxQuantity = Math.min(item.stock, MAX_QUANTITY);
  const baseCents = form.baseValues.price == null ? null : Math.round(form.baseValues.price * 100);
  const priceOnly = mode === "update" && quantity === form.baseQuantity && cents !== baseCents;
  const validQuantity = quantity != null && Number.isSafeInteger(quantity) && quantity >= 1 && (quantity <= maxQuantity || priceOnly);
  const validPrice = Number.isSafeInteger(cents) && cents >= 1 && cents <= MAX_PRICE_CENTS;
  const validCategory = !!categoryId && (item.category_locked || categoryIds.has(categoryId));
  const description = normalizedDescription(form.description);
  const textChanged = description !== normalizedDescription(form.baseValues.description);
  const length = descriptionLength(description);
  const invalidControl = /[\p{Cc}\p{Surrogate}]/u.test(description.replace(/[\n\t]/g, ""));
  const validDescription = length >= descriptionMin && length <= descriptionMax && !invalidControl;
  const publishedDescription = mode === "create" && textChanged ? description : undefined;
  const canEditDescription = !item.legacy_conflict && (mode === "create" || item.category_locked);
  const product = `${item.pn} ${item.quality === "good" ? "好件" : "坏件"}`;
  const operationBase = { skuId: item.sku_id, product };
  const writable = !locked && !conflict;
  const actions: { publish?: ListingOperation; delist?: ListingOperation; description?: ListingOperation } = {};
  if (writable && !item.legacy_conflict && quantity != null && categoryId && validQuantity && validPrice &&
      validCategory && (item.category_locked || item.images.length > 0) &&
      (publishedDescription === undefined || validDescription)) {
    const money = `¥ ${(cents / 100).toFixed(2)} / 件`;
    actions.publish = {
      ...operationBase,
      action: "publish",
      detail: priceOnly ? `新单价 ${money}` : `${quantity} 件 · ${money}`,
      input: {
        quantity, price: cents, category_id: categoryId, mode, expected_revision: form.baseRevision,
        ...(publishedDescription === undefined ? {} : { description: publishedDescription }),
      },
    };
  }
  if (writable && item.state === "published" && item.listing_revision) {
    actions.delist = { ...operationBase, action: "delist", input: { expected_revision: item.listing_revision } };
  }
  if (writable && canEditDescription && item.category_locked && item.listing_revision && textChanged && validDescription) {
    actions.description = {
      ...operationBase, action: "description", input: { description, expected_revision: form.baseRevision ?? item.listing_revision },
    };
  }
  return { actions, canEditDescription, conflict, invalidControl, length, locked, maxQuantity, product,
    invalidDescription: textChanged && !validDescription };
}

function singleConfirmation(operation: ListingOperation): ListingConfirmation {
  if (operation.action === "description") {
    return { title: "确认提交商品简介？", label: "确认提交简介", operations: [operation] };
  }
  if (operation.action === "delist") {
    return { title: "确认从闲鱼下架？", label: "确认下架", operations: [operation] };
  }
  const mode = operation.input.mode;
  const label = mode === "update" ? "更新挂牌" : mode === "relist" ? "重新上架" : "上架";
  return {
    title: mode === "update" ? "确认更新闲鱼挂牌？" : `确认将该商品${label}到闲鱼？`,
    label: `确认${label}`, operations: [operation],
  };
}

function awaitingQueue(submission: Submission | undefined, item: XgjInventoryItem) {
  return submission?.status === "queued" && submission.operation.input.expected_revision === item.listing_revision;
}

function ListingRow({ item, form, row, categories, enabled, busy, isSubmitting, selected, onSelected, onEdit, onReset, onRebase, onConfirm, feedback }: {
  item: XgjInventoryItem;
  form: ListingDraft;
  row: ReturnType<typeof listingActions>;
  categories: CategoryOption[];
  enabled: boolean;
  busy: boolean;
  isSubmitting: () => boolean;
  selected: boolean;
  onSelected: (checked: boolean) => void;
  onEdit: (values: Partial<ListingValues>) => void;
  onReset: () => void;
  onRebase: () => void;
  onConfirm: (operation: ListingOperation) => void;
  feedback?: Submission;
}) {
  const { actions, canEditDescription, conflict, invalidControl, invalidDescription, length, locked, maxQuantity, product } = row;
  const awaiting = awaitingQueue(feedback, item);
  const fieldsLocked = locked || busy || conflict || awaiting;
  const { quantity, price, categoryId, description } = form;
  const publishLabel = form.baseMode === "update" ? "更新挂牌" : form.baseMode === "relist" ? "重新上架" : "上架";
  const currentStatus = status[item.state];
  const descriptionError = invalidControl ? "商品简介含有不支持的字符" :
    `商品简介须为 ${descriptionMin}–${descriptionMax} 字符，中文等字符按 2 个计`;
  const canSubmit = enabled && !busy && !awaiting && feedback?.status !== "unknown";
  return (
    <article className="xgj-listing" aria-label={product}>
      <div className="xgj-listing-product">
        <div className="xgj-listing-identity">
          <Checkbox aria-label={`选择 ${product}`} checked={selected} disabled={busy || locked} onChange={(event) => onSelected(event.target.checked)} />
          <Link className="xgj-listing-pn" to={`/pn/${encodeURIComponent(item.pn_id)}?grade=${item.quality}`}
            aria-disabled={busy || undefined} onClick={(event) => { if (isSubmitting()) event.preventDefault(); }}>{item.pn}</Link>
          <Tag>{item.quality === "good" ? "好件" : "坏件"}</Tag>
        </div>
        <Typography.Paragraph type="secondary">{item.description || "暂无描述"}</Typography.Paragraph>
        {!item.images.length ? <Typography.Text type="secondary">暂无商品图片</Typography.Text> :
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
            disabled={fieldsLocked || item.stock === 0} onChange={(value) => onEdit({ quantity: value })} />
        </label>
        <label className="xgj-listing-price">
          <span>单价（元）</span>
          <InputNumber aria-label="单价（元）" min={0.01} max={MAX_PRICE_CENTS / 100} precision={2} value={price} placeholder="填写单价"
            disabled={fieldsLocked} onChange={(value) => onEdit({ price: value })} />
        </label>
        <div className="xgj-listing-category">
          <div>闲鱼类目</div>
          <Select aria-label="闲鱼类目" showSearch optionFilterProp="label" options={categories} value={categoryId ?? undefined}
            placeholder="选择类目" disabled={fieldsLocked || item.category_locked} onChange={(value) => onEdit({ categoryId: value })} />
        </div>
        {canEditDescription && <div className="xgj-listing-description">
          <label htmlFor={`xgj-description-${item.sku_id}`}>商品简介</label>
          <Input.TextArea id={`xgj-description-${item.sku_id}`} autoSize={{ minRows: 2, maxRows: 5 }} value={description}
            disabled={fieldsLocked} status={invalidDescription ? "error" : undefined}
            aria-invalid={invalidDescription || undefined} aria-describedby={`xgj-description-count-${item.sku_id}`}
            onChange={(event) => onEdit({ description: event.target.value })} />
          <Typography.Text id={`xgj-description-count-${item.sku_id}`} type={invalidDescription ? "danger" : "secondary"}>
            {invalidDescription ? descriptionError : `${length} / ${descriptionMax}`}
          </Typography.Text>
        </div>}
      </div>
      <div className="xgj-listing-actions">
        <Tag color={currentStatus.color}>{currentStatus.label}</Tag>
        {!locked && <div className="xgj-listing-buttons">
          <Button type="primary" disabled={!canSubmit || !actions.publish} onClick={() => actions.publish && onConfirm(actions.publish)}>{publishLabel}</Button>
          {item.state === "published" && <Button danger disabled={!canSubmit || !actions.delist} onClick={() => actions.delist && onConfirm(actions.delist)}>下架</Button>}
          {canEditDescription && item.category_locked && <Button disabled={!canSubmit || !actions.description}
            onClick={() => actions.description && onConfirm(actions.description)}>保存简介</Button>}
        </div>}
        {conflict && !locked && <>
          <Typography.Text role="alert" type="warning">挂牌已变化。载入最新值后可重新编辑，当前草稿会被替换。</Typography.Text>
          <Button disabled={busy} onClick={onReset}>载入最新值</Button>
          <Button disabled={busy} onClick={onRebase}>核对最新值并保留草稿</Button>
        </>}
        {item.error && <Typography.Text type="danger">{item.error}</Typography.Text>}
        {feedback && <Typography.Text role={feedback.status === "queued" ? "status" : "alert"}
          type={feedback.status === "queued" ? "secondary" : "danger"}>{feedback.text}</Typography.Text>}
      </div>
    </article>
  );
}

function ConfirmationDialog({ confirmation, enabled, changed, cancel, submit }: {
  confirmation: ListingConfirmation;
  enabled: boolean;
  changed: boolean;
  cancel: () => void;
  submit: () => void;
}) {
  const bulk = confirmation.skipped !== undefined;
  const count = confirmation.operations.length;
  return (
    <Modal open title={confirmation.title} okText={confirmation.label} cancelText="取消" onCancel={cancel} onOk={submit}
      okButtonProps={{ disabled: !enabled || changed, danger: confirmation.operations[0].action === "delist" }}>
      {changed && <Alert showIcon type="warning" message="库存或挂牌信息已变化，请取消后重新确认" />}
      {bulk && <Typography.Paragraph>
        本次提交 {count} 项{confirmation.skipped ? `，另有 ${confirmation.skipped} 项不符合本次操作条件` : ""}
      </Typography.Paragraph>}
      <ul className="xgj-listing-operation-list">
        {confirmation.operations.map((operation) => <li key={operation.skuId}>
          <Typography.Paragraph strong>{operation.product}</Typography.Paragraph>
          {operation.detail && <Typography.Paragraph>{operation.detail}</Typography.Paragraph>}
          {operation.action !== "delist" && operation.input.description !== undefined &&
            <Typography.Paragraph className="xgj-listing-description-preview">{operation.input.description}</Typography.Paragraph>}
        </li>)}
      </ul>
    </Modal>
  );
}

async function enqueue(operation: ListingOperation, signal: AbortSignal) {
  const result = operation.action === "publish"
    ? await publishXgjInventory(operation.skuId, operation.input, signal)
    : operation.action === "delist"
      ? await delistXgjInventory(operation.skuId, operation.input, signal)
      : await updateXgjDescription(operation.skuId, operation.input, signal);
  if (result?.status !== "queued" || !result.job_id) throw new ApiError(0, "未收到有效的任务回执");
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

function sameOperation(a: ListingOperation, b: ListingOperation | undefined) {
  return b?.skuId === a.skuId && b.action === a.action && b.product === a.product &&
    JSON.stringify(b.input) === JSON.stringify(a.input);
}

function InventoryListings({ active, mutation }: { active: boolean; mutation: MutableRefObject<AbortController | null> }) {
  const cache = usePageCache();
  const session = useMemo(() => {
    const existing = inventorySessions.get(cache);
    if (existing) return existing;
    const created: InventorySession = { drafts: {}, feedback: {} };
    inventorySessions.set(cache, created);
    return created;
  }, [cache]);
  const [search, setSearch] = useState({ q: "", page: 1 });
  const [drafts, setDrafts] = useState(session.drafts);
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [confirmation, setConfirmation] = useState<ListingConfirmation>();
  const [feedback, setFeedback] = useState(session.feedback);
  const [batchResult, setBatchResult] = useState<Submission[]>();
  const [progress, setProgress] = useState<{ completed: number; total: number }>();
  const writing = useRef<ListingOperation>();
  const mounted = useRef(false);
  const view = useRef({ active, search });
  if (view.current.active !== active || view.current.search !== search) view.current = { active, search };
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const operation = writing.current;
      if (operation) {
        session.feedback = { ...session.feedback, [operation.skuId]: {
          operation, status: "unknown", text: "提交结果未知，请刷新核对后再操作",
        } };
      }
      mutation.current?.abort();
    };
  }, [mutation, session]);
  useEffect(() => {
    if (!active) {
      setSelected(new Set());
      setConfirmation(undefined);
    }
  }, [active]);

  const queryKey = [...inventoryKey, search];
  const listing = useQuery({
    queryKey,
    queryFn: ({ signal }) => listXgjInventory(search.q, search.page, PAGE_SIZE, signal),
    enabled: active,
    refetchOnMount: "always",
    refetchInterval: (query) => query.state.data?.items.some(({ state }) => state === "queued" || state === "running") ? 3_000 : 15_000,
  }, cache);
  const categories = useQuery({ queryKey: ["xgj-categories"], queryFn: ({ signal }) => listXgjCategories(signal), staleTime: 60_000, enabled: active }, cache);
  const options = useMemo(() => categories.data?.items.map(({ id, name }) => ({ value: id, label: name })) ?? [], [categories.data]);
  const categoryIds = useMemo(() => new Set(options.map(({ value }) => value)), [options]);
  useEffect(() => {
    const items = listing.data?.items;
    if (!listing.isFetchedAfterMount || listing.isError || !items?.length) return;
    const old = session.drafts;
    let next = old;
    for (const item of items) {
      const draft = old[item.sku_id];
      if (!draft) continue;
      const settled = settleDraft(item, draft, feedback[item.sku_id]);
      if (settled === draft) continue;
      if (next === old) next = { ...old };
      if (settled) next[item.sku_id] = settled;
      else delete next[item.sku_id];
    }
    if (next !== old) {
      session.drafts = next;
      setDrafts(next);
    }
  }, [listing.data, listing.isError, listing.isFetchedAfterMount, feedback, session]);
  const rows = (listing.data?.items ?? []).map((item) => {
    const defaults = listingDefaults(item);
    const form = drafts[item.sku_id] ?? defaults;
    return { item, form, row: listingActions(item, form, categoryIds) };
  });
  const selectable = rows.filter(({ row }) => !row.locked);
  const checkedRows = selectable.filter(({ item }) => selected.has(item.sku_id));
  const bulkPublish: ListingOperation[] = [];
  const bulkDelist: ListingOperation[] = [];
  for (const { item, row: { actions } } of checkedRows) {
    if (feedback[item.sku_id]?.status === "unknown" || awaitingQueue(feedback[item.sku_id], item)) continue;
    if (actions.publish?.action === "publish" && actions.publish.input.mode !== "update") bulkPublish.push(actions.publish);
    if (actions.delist) bulkDelist.push(actions.delist);
  }
  const enabled = active && listing.isFetchedAfterMount && listing.data?.enabled === true && !listing.isError;
  const busy = !!progress;
  const total = listing.data?.total ?? 0;
  const batchChanged = confirmation?.skipped !== undefined && (() => {
    const latest = confirmation.operations[0].action === "publish" ? bulkPublish : bulkDelist;
    return latest.length !== confirmation.operations.length || checkedRows.length - latest.length !== confirmation.skipped ||
      confirmation.operations.some((operation) => !sameOperation(operation, latest.find(({ skuId }) => skuId === operation.skuId)));
  })();

  async function refresh() {
    await cache.cancelQueries({ queryKey: inventoryKey });
    await cache.invalidateQueries({ queryKey: inventoryKey });
  }

  async function reload() {
    const requestedView = view.current;
    const sameView = () => mounted.current && requestedView.active && view.current === requestedView;
    const previous = session.feedback;
    await cache.cancelQueries({ queryKey, exact: true });
    if (!sameView()) return;
    try {
      const [refreshed] = await Promise.all([listing.refetch({ throwOnError: true }), categories.refetch()]);
      if (sameView() && !mutation.current && refreshed.isSuccess && refreshed.data) {
        const refreshedIds = new Set(refreshed.data.items.map(({ sku_id }) => sku_id));
        session.feedback = Object.fromEntries(Object.entries(session.feedback).filter(([id, result]) =>
          result.status !== "unknown" || result !== previous[id] || !refreshedIds.has(id)));
        setFeedback(session.feedback);
      }
    } catch {
      // 失败或取消的回读不解除对未知提交的限制。
    }
  }

  function saveDraft(id: string, draft?: ListingDraft) {
    const next = { ...session.drafts };
    if (draft) next[id] = draft;
    else delete next[id];
    session.drafts = next;
    setDrafts(next);
  }

  function changeSearch(next: typeof search) {
    if (mutation.current || (next.q === search.q && next.page === search.page)) return;
    setSelected(new Set());
    setConfirmation(undefined);
    setSearch(next);
  }

  function confirmBatch(operations: ListingOperation[], label: string) {
    if (!enabled || busy || !operations.length) return;
    setConfirmation({
      title: `确认批量${label}？`, label: `确认批量${label}`, operations,
      skipped: checkedRows.length - operations.length,
    });
  }

  async function submit(approved: ListingConfirmation) {
    if (!enabled || mutation.current || batchChanged) return;
    const bulk = approved.skipped !== undefined;
    const approvedView = view.current;
    const controller = new AbortController();
    mutation.current = controller;
    setConfirmation(undefined);
    setProgress({ completed: 0, total: approved.operations.length });
    if (bulk) setBatchResult(undefined);
    const results: Submission[] = [];
    function record(result: Submission) {
      results.push(result);
      session.feedback = { ...session.feedback, [result.operation.skuId]: result };
      setFeedback(session.feedback);
      setProgress({ completed: results.length, total: approved.operations.length });
    }
    let stopped = false;
    try {
      for (const operation of approved.operations) {
        if (controller.signal.aborted) return;
        const current = cache.getQueryData<Awaited<ReturnType<typeof listXgjInventory>>>(queryKey);
        if (stopped || view.current !== approvedView || !current?.enabled || cache.getQueryState(queryKey)?.status === "error") {
          record({ operation, status: "not_sent", text: "未提交，请刷新核对后再操作" });
          continue;
        }
        if (bulk) {
          const item = current.items.find(({ sku_id }) => sku_id === operation.skuId);
          const currentOperation = item && listingActions(item, drafts[item.sku_id] ?? listingDefaults(item), categoryIds).actions[operation.action];
          if (!sameOperation(operation, currentOperation)) {
            record({ operation, status: "rejected", text: "库存或挂牌信息已变化，请重新确认" });
            continue;
          }
        }
        writing.current = operation;
        try {
          await enqueue(operation, controller.signal);
          if (controller.signal.aborted) return;
          record({ operation, status: "queued", text: "任务已提交" });
        } catch (error) {
          if (controller.signal.aborted) return;
          const status = error instanceof ApiError ? error.status : 0;
          const unknown = status === 0 || status >= 500;
          record({
            operation,
            status: unknown ? "unknown" : "rejected",
            text: unknown ? "提交结果未知，请刷新核对后再操作" : error instanceof Error ? error.message : "操作未完成",
          });
          stopped = unknown || status === 401 || status === 403;
        } finally {
          writing.current = undefined;
        }
      }
      if (bulk) setBatchResult(results);
      const submitted = results.filter(({ status }) => status === "queued").map(({ operation }) => operation);
      setSelected((old) => {
        const next = new Set(old);
        submitted.forEach(({ skuId }) => next.delete(skuId));
        return next;
      });
      await refresh();
    } finally {
      if (!controller.signal.aborted) setProgress(undefined);
      mutation.current = null;
    }
  }

  const queuedCount = batchResult?.filter(({ status }) => status === "queued").length ?? 0;

  return (
    <>
      <div className="xgj-listing-toolbar">
        <Input.Search aria-label="搜索库存" placeholder="搜索 PN 或描述" allowClear maxLength={120} disabled={busy}
          onSearch={(value) => changeSearch({ q: value.trim(), page: 1 })} />
        <Button disabled={busy} onClick={() => { void reload(); }}>刷新</Button>
      </div>
      {listing.data?.enabled === false && <Alert type="warning" showIcon message="闲管家上架服务尚未启用" />}
      {categories.isError && <Alert type="error" showIcon message="闲鱼类目加载失败，请刷新重试" />}
      {categories.isSuccess && !options.length && <Alert type="warning" showIcon message="暂无可选闲鱼类目" />}
      {listing.isError && <Alert type="error" showIcon message={listing.error.message} />}
      {listing.isPending && <div className="xgj-listing-empty"><Spin aria-label="正在加载库存" /></div>}
      {listing.isSuccess && !rows.length && <Empty description="没有符合条件的库存" />}
      {rows.length > 0 && <div className="xgj-bulk-toolbar">
        <Checkbox checked={selectable.length > 0 && checkedRows.length === selectable.length}
          indeterminate={checkedRows.length > 0 && checkedRows.length < selectable.length} disabled={busy || !selectable.length}
          onChange={(event) => setSelected(new Set(event.target.checked ? selectable.map(({ item }) => item.sku_id) : []))}>全选本页</Checkbox>
        <Typography.Text type="secondary">本页已选 {checkedRows.length} 项</Typography.Text>
        <Button type="primary" disabled={busy || !enabled || !bulkPublish.length}
          onClick={() => confirmBatch(bulkPublish, "上架")}>批量上架</Button>
        <Button danger disabled={busy || !enabled || !bulkDelist.length}
          onClick={() => confirmBatch(bulkDelist, "下架")}>批量下架</Button>
      </div>}
      {progress && progress.total > 1 && <Typography.Paragraph role="status">
        正在提交 {progress.completed} / {progress.total} 项
      </Typography.Paragraph>}
      {batchResult && <Alert showIcon type={batchResult.length === queuedCount ? "success" : "warning"}
        message={`已提交 ${queuedCount} 项，共 ${batchResult.length} 项`} closable onClose={() => setBatchResult(undefined)}
        description={<ul className="xgj-listing-operation-list">
          {batchResult.map(({ operation, text }) => <li key={operation.skuId}>{`${operation.product} · ${text}`}</li>)}
        </ul>} />}
      <div className="xgj-listing-results">
        {rows.map(({ item, row, form }) => <ListingRow key={item.sku_id} item={item} form={form} row={row} categories={options}
          enabled={enabled} busy={busy} isSubmitting={() => mutation.current !== null}
          selected={!row.locked && selected.has(item.sku_id)} feedback={feedback[item.sku_id]}
          onSelected={(checked) => setSelected((old) => {
            const next = new Set(old);
            if (checked) next.add(item.sku_id);
            else next.delete(item.sku_id);
            return next;
          })}
          onEdit={(values) => saveDraft(item.sku_id, { ...(session.drafts[item.sku_id] ?? form), ...values })}
          onReset={() => saveDraft(item.sku_id)}
          onRebase={() => saveDraft(item.sku_id, rebaseDraft(item, form, "all"))}
          onConfirm={(operation) => setConfirmation(singleConfirmation(operation))} />)}
      </div>
      {total > PAGE_SIZE && <Pagination current={search.page} pageSize={PAGE_SIZE} total={total} disabled={busy}
        showSizeChanger={false} onChange={(page) => changeSearch({ ...search, page })} />}
      {confirmation && active && <ConfirmationDialog confirmation={confirmation} enabled={enabled && !busy} changed={!!batchChanged}
        cancel={() => setConfirmation(undefined)} submit={() => { void submit(confirmation); }} />}
    </>
  );
}

export default function XgjInventoryPage() {
  const [params, setParams] = useSearchParams();
  const mutation = useRef<AbortController | null>(null);
  const active = params.get("tab") === "store" ? "store" : "inventory";
  return (
    <Card title="库存上架" className="xgj-inventory">
      <Tabs activeKey={active} onChange={(tab) => {
        if (mutation.current) return;
        const next = new URLSearchParams(params);
        if (tab === "store") next.set("tab", tab);
        else next.delete("tab");
        setParams(next);
      }} items={[
        { key: "inventory", label: "商城库存", children: <InventoryListings active={active === "inventory"} mutation={mutation} /> },
        { key: "store", label: "店铺在售", children: <StoreListings active={active === "store"} /> },
      ]} />
    </Card>
  );
}
