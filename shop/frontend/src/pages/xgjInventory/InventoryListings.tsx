import { useState, type MutableRefObject } from "react";
import { Alert, Button, Checkbox, Empty, Input, Pagination, Segmented, Select, Spin, Typography } from "antd";
import { shopName } from "./shopName";
import XgjBatchHistory from "../XgjBatchHistory";
import { planBatch } from "./batchPlan";
import { ConfirmationDialog } from "./ConfirmationDialog";
import { InventoryResults } from "./InventoryResults";
import { MAX_BATCH, PAGE_SIZE, type ListingOperation, type ViewMode } from "./model";
import { useInventoryQuery, type InventoryQuery } from "./useInventoryQuery";
import { useInventorySelection, type InventorySelection } from "./useInventorySelection";
import { useListingSession } from "./useListingSession";
import { useSubmissions } from "./useSubmissions";

function InventoryToolbar({
  query, selection, viewMode, setViewMode, busy, pending, reload,
}: {
  query: Pick<InventoryQuery, "search" | "activeShop" | "shops" | "rawItems" | "listing" | "syncing" | "syncCategories">;
  selection: Pick<InventorySelection, "changeSearch" | "switchActiveShop">;
  viewMode: ViewMode;
  setViewMode: (mode: ViewMode) => void;
  busy: boolean;
  pending: boolean;
  reload: () => Promise<void>;
}) {
  const { search, activeShop, shops, rawItems, listing, syncing, syncCategories } = query;
  const { changeSearch, switchActiveShop } = selection;
  const unavailable = !!activeShop && !shops.some(s => s.login === activeShop);
  return (
    <div className="xgj-listing-toolbar">
      <Input.Search
        key={search.q}
        aria-label="搜索库存"
        placeholder="搜索 PN 或描述"
        allowClear
        defaultValue={search.q}
        maxLength={256}
        disabled={busy}
        onSearch={(value) => changeSearch({ ...search, q: value.trim(), page: 1 })}
      />
      <Checkbox
        checked={search.includeZeroStock}
        disabled={busy}
        onChange={(event) => changeSearch({ ...search, includeZeroStock: event.target.checked, page: 1 })}
      >
        含零库存
      </Checkbox>
      {shops.length > 0 && (
        <Segmented
          aria-label="上架视图模式"
          value={viewMode}
          disabled={busy}
          options={[
            { label: "单店视图", value: "single" },
            { label: "多店矩阵", value: "matrix" },
          ]}
          onChange={(value) => setViewMode(value as ViewMode)}
        />
      )}
      {viewMode === "single" && (shops.length > 1 || unavailable) && (
        <Select
          className="xgj-shop-picker"
          aria-label="当前操作店铺"
          virtual={false}
          value={unavailable ? undefined : activeShop ?? rawItems[0]?.shop ?? shops[0]?.login}
          placeholder={listing.isPending ? "正在加载店铺" : "店铺不可用，请重新选择"}
          disabled={busy || pending}
          onChange={(shop) => !busy && !pending && switchActiveShop(shop)}
          options={shops.map(({ login, is_pro }) => ({
            value: login,
            label: `${shopName(shops, login)}${is_pro === false ? "（普通号限1件）" : is_pro === true ? "（鱼小铺）" : ""}`,
          }))}
        />
      )}
      <Button disabled={busy} onClick={() => { void reload(); }}>刷新</Button>
      {!!shops.length && <Button loading={syncing} disabled={busy} onClick={() => void syncCategories()}>同步闲鱼类目</Button>}
    </div>
  );
}

export function InventoryListings({ active, mutation, isAdmin }: { active: boolean; isAdmin: boolean; mutation: MutableRefObject<AbortController | null> }) {
  const [viewMode, setViewMode] = useState<ViewMode>("single");
  const query = useInventoryQuery(active, mutation);
  const selection = useInventorySelection(query);
  const state = useListingSession(query, selection.selected);
  const {
    cache, search, shops, listing, categories, options, total, enabled,
    serverBatches, noShop, categoryNotice, setCategoryNotice,
  } = query;
  const {
    changeSearch, setSelected, loadingSelection, selectItems, selectMatches, bulkShops, setBulkShops,
    batchError, setBatchError, confirmation, setConfirmation,
  } = selection;
  const { session, reload, skipPrices } = state;
  const { rows, selectable, thisPageSelected, checkedRows, bulkPublish, bulkDelist, waitingPrices, batchChanged, previewBatch } =
    planBatch(query, selection, state);
  const { pending, canReplay, runBatch, receipt, progress, batchResult, setBatchResult, submit } =
    useSubmissions(query, selection, state);
  const busy = !!progress || loadingSelection;
  const queuedCount = batchResult?.filter(({ status }) => status === "queued").length ?? 0;

  function confirmBatch(operations: ListingOperation[], label: string) {
    if (!enabled || busy || pending || !operations.length) return;
    setConfirmation(previewBatch(operations, label));
  }

  return (
    <>
      <InventoryToolbar query={query} selection={selection} viewMode={viewMode} setViewMode={setViewMode}
        busy={busy} pending={!!pending} reload={reload} />
      {noShop && <Alert type="warning" showIcon message="暂无可用店铺，请核对店铺授权后刷新。当前仅可查看库存和核对已有批次。" />}
      {listing.data?.enabled === false && <Alert type="warning" showIcon message="闲管家上架服务尚未启用" />}
      {pending && <Alert type="warning" showIcon message={`批次 ${pending.id} 的受理结果未知`}
        description={<div className="xgj-batch-head">
          <span>请核对这 {pending.operations.length} 项的回执，再继续批量操作。</span>
          <Button disabled={busy} onClick={() => { void runBatch(pending, true); }}>核对批次</Button>
          {canReplay && <Button disabled={busy || !enabled} onClick={() => { void runBatch(pending); }}>按原编号重试</Button>}
        </div>} />}
      {batchError && <Alert type="error" showIcon message={batchError} closable onClose={() => setBatchError(undefined)} />}
      {(serverBatches || receipt) && <XgjBatchHistory key={receipt?.request_id ?? "recent"} receipt={receipt} shops={shops}
        active={active} cache={cache} busy={busy} locate={(pn) => {
          if (search.q === pn && search.page === 1) void reload();
          else changeSearch({ ...search, q: pn, page: 1 });
        }} />}
      {categoryNotice && <Alert type={categoryNotice.ok ? "success" : "error"} closable onClose={() => setCategoryNotice(undefined)} message={categoryNotice.text} />}
      {categories.isError && <Alert type="error" showIcon message="闲鱼类目加载失败，请刷新重试" />}
      {categories.isSuccess && !options.length && <Alert type="warning" showIcon message="暂无可选闲鱼类目" />}
      {listing.isError && <Alert type="error" showIcon message={listing.error.message} />}
      {listing.isPending && <div className="xgj-listing-empty"><Spin aria-label="正在加载库存" /></div>}
      {listing.isSuccess && !rows.length && <Empty description="没有符合条件的库存" />}
      {rows.length > 0 && <div className="xgj-bulk-toolbar">
        <Checkbox
          checked={selectable.length > 0 && thisPageSelected.length === selectable.length}
          indeterminate={thisPageSelected.length > 0 && thisPageSelected.length < selectable.length}
          disabled={busy || noShop || !selectable.length}
          onChange={(event) => selectItems((event.target.checked ? selectable : rows).map(({ item }) => item), event.target.checked)}
        >
          全选本页
        </Checkbox>
        {serverBatches && total > PAGE_SIZE && (total <= MAX_BATCH
          ? <Button type="link" size="small" loading={loadingSelection} disabled={busy || noShop} onClick={() => { void selectMatches(); }}>
            选择全部 {total} 项
          </Button>
          : <Typography.Text type="secondary">可跨页选择，最多 {MAX_BATCH} 项</Typography.Text>)}
        <Typography.Text type="secondary">{serverBatches ? `共选 ${checkedRows.length} 项` : `本页已选 ${checkedRows.length} 项`}</Typography.Text>
        {shops.length > 1 && checkedRows.length > 0 && (
          <Select<string[]>
            mode="multiple"
            className="xgj-shop-picker"
            aria-label="批量目标店铺"
            virtual={false}
            optionFilterProp="label"
            placeholder={query.activeShop ? `默认店铺 · ${shopName(shops, query.activeShop)}（可多选）` : "选择批量目标店铺"}
            value={bulkShops}
            disabled={busy || !!pending}
            onChange={(values) => setBulkShops(values)}
            options={shops.map(({ login }) => ({ value: login, label: shopName(shops, login) }))}
          />
        )}
        {serverBatches && checkedRows.length > 0 && <Button type="link" size="small" disabled={busy} onClick={() => setSelected(new Map())}>清空选择</Button>}
        <div className="xgj-bulk-actions">
          {waitingPrices.length > 0 && <Button size="small" type="link" disabled={busy}
            onClick={() => skipPrices(waitingPrices)}>
            跳过 {waitingPrices.length} 项查询，沿用成交价或手填
          </Button>}
          <Button type="primary" disabled={busy || !enabled || !!pending || !!waitingPrices.length || !bulkPublish.length}
            onClick={() => confirmBatch(bulkPublish, "上架")}>批量上架</Button>
          <Button danger disabled={busy || !enabled || !!pending || !bulkDelist.length}
            onClick={() => confirmBatch(bulkDelist, "下架")}>批量下架</Button>
        </div>
      </div>}
      {progress && progress.total > 1 && <Typography.Paragraph role="status">
        {session.pending ? `正在核对 ${progress.total} 项批次回执` : `正在提交 ${progress.completed} / ${progress.total} 项`}
      </Typography.Paragraph>}
      {batchResult && <Alert showIcon type={batchResult.length === queuedCount ? "success" : "warning"}
        message={`已提交 ${queuedCount} 项，共 ${batchResult.length} 项`} closable onClose={() => setBatchResult(undefined)}
        description={<ul className="xgj-listing-operation-list">
          {batchResult.map(({ operation, text }) => <li key={operation.key}>{`${operation.product}${operation.shopLabel ? `（${operation.shopLabel}）` : ""} · ${text}`}</li>)}
        </ul>} />}
      <InventoryResults isAdmin={isAdmin} rows={rows} viewMode={viewMode} query={query} selection={selection} state={state}
        busy={busy || noShop} pending={pending} />
      {total > PAGE_SIZE && <Pagination current={search.page} pageSize={PAGE_SIZE} total={total} disabled={busy}
        showSizeChanger={false} onChange={(page) => changeSearch({ ...search, page })} />}
      {confirmation && active && <ConfirmationDialog confirmation={confirmation} enabled={enabled && !busy} changed={batchChanged}
        cancel={() => setConfirmation(undefined)} submit={() => { void submit(confirmation, batchChanged); }} />}
    </>
  );
}
