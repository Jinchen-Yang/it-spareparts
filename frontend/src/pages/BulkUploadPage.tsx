import { useEffect, useRef, useState, type DragEvent } from "react";
import { Alert, Button, Card, Checkbox, Empty, Input, Space, Tag, Typography } from "antd";
import { FolderOpenOutlined, InboxOutlined, UploadOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";
import { listPn } from "../api";
import type { MatchedPn } from "../api/uploads";
import { UploadBoundary, useUploads } from "../uploads/GlobalUploadProvider";
import { BulkUploadQueue, type BulkUploadItem } from "../uploads/BulkUploadQueue";
import { collectDroppedFiles, collectSelectedFiles, type CollectionIssue, type CollectionOptions, type CollectionSummary } from "../uploads/collectFiles";

const DRAG_TYPE = "application/x-pn-upload-items";

function statusLabel(item: BulkUploadItem): string {
  switch (item.stage) {
    case "matching": return "正在匹配文件名";
    case "unmatched": return "待归类";
    case "queued": return "等待上传";
    case "signing": return "1/3 准备上传";
    case "uploading": return "2/3 直传图片";
    case "registering": return "3/3 登记到 PN";
    case "paused": return "已暂停，请在全局面板继续";
    case "cancelled": return "已取消";
    case "done": return item.restored ? "完成，已恢复图片" : "上传完成";
    case "duplicate": return "重复，此 PN 已有同图";
    case "failed": return item.failureStep === "match" ? "匹配失败，待重试" : item.uploaded ? "登记失败" : "上传失败";
  }
}

function canClassify(item: BulkUploadItem) { return item.stage === "unmatched" || (item.stage === "failed" && item.failureStep === "match"); }

export default function BulkUploadPage() { return <UploadBoundary><BulkUploadContent /></UploadBoundary>; }

function BulkUploadContent() {
  const { queue: globalQueue } = useUploads();
  const [items, setItems] = useState<BulkUploadItem[]>([]);
  const [collecting, setCollecting] = useState(false);
  const [issues, setIssues] = useState<CollectionIssue[]>([]);
  const [selected, setSelected] = useState<number[]>([]);
  const [target, setTarget] = useState<MatchedPn | null>(null);
  const [search, setSearch] = useState("");
  const [searching, setSearching] = useState(false);
  const [results, setResults] = useState<MatchedPn[]>([]);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [searched, setSearched] = useState(false);
  const [resultTotal, setResultTotal] = useState(0);
  const [dropActive, setDropActive] = useState(false);
  const [targetActive, setTargetActive] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const queue = useRef<BulkUploadQueue | null>(null);
  const collectionController = useRef<AbortController | null>(null);
  const searchController = useRef<AbortController | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    if (!globalQueue) return;
    queue.current = new BulkUploadQueue(setItems, globalQueue);
    return () => {
      alive.current = false;
      collectionController.current?.abort();
      searchController.current?.abort();
      queue.current?.dispose();
      queue.current = null;
      if (fileInput.current) fileInput.current.value = "";
      if (folderInput.current) folderInput.current.value = "";
    };
  }, [globalQueue]);

  const unclassified = items.filter(canClassify);
  const unclassifiedIds = unclassified.map((item) => item.id);
  const checkedIds = selected.filter((id) => unclassifiedIds.includes(id));
  const completed = items.filter((item) => ["done", "duplicate"].includes(item.stage)).length;
  const failed = items.filter((item) => item.stage === "failed").length;
  const processing = items.filter((item) => ["matching", "queued", "signing", "uploading", "registering"].includes(item.stage)).length;

  async function collect(load: (options: CollectionOptions) => Promise<CollectionSummary>) {
    if (collectionController.current) { setNotice("正在读取上一批文件，请稍后重新拖入这一批。"); return; }
    if (!queue.current) return;
    const controller = new AbortController();
    collectionController.current = controller;
    const currentQueue = queue.current;
    const ids: number[] = [];
    setCollecting(true);
    setNotice(null);
    try {
      await load({ signal: controller.signal, onFile: (file) => { if (!controller.signal.aborted) ids.push(currentQueue.add(file)); }, onIssue: (issue) => { if (!controller.signal.aborted) setIssues((values) => [...values, issue]); } });
      if (!controller.signal.aborted && ids.length === 0) setNotice("没有读取到文件，可选择图片重试。");
    } catch (error) {
      if (!controller.signal.aborted) setIssues((values) => [...values, { relativePath: "本次文件选择", message: error instanceof Error ? error.message : "文件读取失败，请重新选择。" }]);
    } finally {
      if (!controller.signal.aborted && alive.current) {
        setCollecting(false);
        void currentQueue.match(ids);
      }
      if (collectionController.current === controller) collectionController.current = null;
    }
  }

  function dropped(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDropActive(false);
    if (event.dataTransfer.types.includes("Files")) void collect((options) => collectDroppedFiles(event.dataTransfer, options));
  }

  async function searchPn() {
    searchController.current?.abort();
    const query = search.trim();
    if (!query) { setResults([]); setSearched(false); setSearching(false); setSearchError(null); return; }
    const controller = new AbortController();
    searchController.current = controller;
    setSearching(true);
    setSearchError(null);
    setSearched(false);
    setResults([]);
    try {
      const response = await listPn({ q: query, page_size: 20 }, controller.signal);
      if (!controller.signal.aborted && alive.current) { setResults(response.items); setResultTotal(response.total); setSearched(true); }
    } catch (error) {
      if (!controller.signal.aborted && alive.current) setSearchError(error instanceof Error ? error.message : "搜索失败，请重试。");
    } finally {
      if (!controller.signal.aborted && alive.current) setSearching(false);
    }
  }

  function assign(ids: number[], destination = target) {
    if (!destination) return;
    const ready = ids.filter((id) => unclassifiedIds.includes(id));
    if (!ready.length) return;
    queue.current?.assign(ready, destination);
    setSelected((values) => values.filter((id) => !ready.includes(id)));
    setNotice(`已将 ${ready.length} 张图片加入 ${destination.pn_display} 的上传队列。`);
  }

  function startDrag(event: DragEvent<HTMLElement>, item: BulkUploadItem) {
    const ids = checkedIds.includes(item.id) ? checkedIds : [item.id];
    event.dataTransfer.setData(DRAG_TYPE, JSON.stringify(ids));
    event.dataTransfer.effectAllowed = "move";
  }

  function dropOnTarget(event: DragEvent<HTMLElement>, destination = target) {
    event.preventDefault();
    setTargetActive(false);
    if (!destination) return;
    try {
      const ids: unknown = JSON.parse(event.dataTransfer.getData(DRAG_TYPE));
      if (Array.isArray(ids)) assign(ids.filter((id): id is number => Number.isSafeInteger(id)), destination);
    } catch { /* 只接受当前页面待归类卡片产生的拖放数据。 */ }
  }

  return <>
    <div className="page-header"><div><h1>批量上传图片</h1><div className="sub">混合文件按名称精确匹配 PN；已整理好的照片可直接在<Link to="/pn">商品列表</Link>拖到对应 PN。</div></div></div>
    <Card>
      <div className={`bulk-dropzone${dropActive ? " is-active" : ""}`} onDragOver={(event) => { if (event.dataTransfer.types.includes("Files")) { event.preventDefault(); event.dataTransfer.dropEffect = "copy"; setDropActive(true); } }} onDragLeave={() => setDropActive(false)} onDrop={dropped} aria-label="拖入照片或文件夹">
        <InboxOutlined aria-hidden="true" />
        <Typography.Title level={2}>拖入照片或整个文件夹</Typography.Title>
        <Typography.Paragraph type="secondary">JPEG、PNG、WebP，单张不超过 20 MB。按文件名匹配，不使用文件夹名或截取 PN 片段。</Typography.Paragraph>
        <Space wrap><Button icon={<UploadOutlined aria-hidden="true" />} disabled={collecting} onClick={() => fileInput.current?.click()}>选择图片</Button><Button icon={<FolderOpenOutlined aria-hidden="true" />} disabled={collecting} onClick={() => folderInput.current?.click()}>选择文件夹</Button></Space>
        {collecting && <div role="status" className="bulk-reading">正在读取文件夹和图片…</div>}
      </div>
      <input ref={fileInput} type="file" multiple accept="image/jpeg,image/png,image/webp" aria-label="选择批量图片" hidden onChange={(event) => { const files = Array.from(event.currentTarget.files || []); event.currentTarget.value = ""; void collect((options) => collectSelectedFiles(files, options)); }} />
      <input ref={folderInput} type="file" multiple {...{ webkitdirectory: "" }} aria-label="选择图片文件夹" hidden onChange={(event) => { const files = Array.from(event.currentTarget.files || []); event.currentTarget.value = ""; void collect((options) => collectSelectedFiles(files, options)); }} />
      <Typography.Paragraph className="bulk-local-note" type="secondary">待归类文件仅保留在本页；确认 PN 后进入全局上传队列，切换页面仍继续，可在右下角暂停、继续或重试。</Typography.Paragraph>
    </Card>
    {notice && <Alert className="bulk-notice" type="info" showIcon message={notice} closable onClose={() => setNotice(null)} />}
    {issues.length > 0 && <Alert className="bulk-notice" type="warning" showIcon message="部分文件未能读取，其余文件继续处理" description={<ul className="collection-issues">{issues.map((issue, index) => <li key={index}>{issue.relativePath}：{issue.message}</li>)}</ul>} />}
    <div className="bulk-summary" aria-live="polite"><Tag>共 {items.length} 张</Tag><Tag color="processing">处理中 {processing}</Tag><Tag color="orange">待归类 {unclassified.length}</Tag><Tag color="green">完成 {completed}</Tag><Tag color={failed ? "red" : "default"}>失败 {failed}</Tag></div>
    <div className="bulk-classification">
      <Card title={`待归类（${unclassified.length}）`} extra={<Checkbox disabled={!unclassified.length} checked={!!unclassified.length && checkedIds.length === unclassified.length} indeterminate={!!checkedIds.length && checkedIds.length < unclassified.length} onChange={(event) => setSelected(event.target.checked ? unclassifiedIds : [])}>全选</Checkbox>}>
        <Typography.Paragraph type="secondary">把图片直接拖到右侧任一搜索结果 PN，或勾选后归档。没有匹配到的文件不会自动新建 PN。</Typography.Paragraph>
        {unclassified.length ? <ul className="unclassified-grid" aria-label="待归类图片">{unclassified.map((item) => <li key={item.id} className="unclassified-card" draggable onDragStart={(event) => startDrag(event, item)}>
          <Checkbox checked={checkedIds.includes(item.id)} onChange={(event) => setSelected((values) => event.target.checked ? [...values, item.id] : values.filter((id) => id !== item.id))} aria-label={`选择 ${item.relativePath}`}><span className="bulk-filename">{item.relativePath}</span></Checkbox>
          {item.previewUrl && <img src={item.previewUrl} alt={`待归类：${item.name}`} loading="lazy" draggable={false} />}
          {item.error && <Typography.Paragraph type="danger" className="bulk-item-error">{item.error}</Typography.Paragraph>}
          <Space wrap>{item.failureStep === "match" && <Button size="small" onClick={() => queue.current?.retry(item.id)} aria-label={`重新匹配 ${item.relativePath}`}>重试匹配</Button>}<Button size="small" onClick={() => queue.current?.remove(item.id)} aria-label={`移除 ${item.relativePath}`}>移除</Button></Space>
        </li>)}</ul> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无待归类图片" />}
      </Card>
      <Card title="选择归档 PN" className="bulk-target-card">
        <Input.Search placeholder="输入 PN 或品牌后搜索" aria-label="搜索归档 PN" value={search} onChange={(event) => setSearch(event.target.value)} onSearch={() => void searchPn()} enterButton="搜索" loading={searching} />
        {searchError && <Alert className="bulk-notice" type="error" message={searchError} />}
        {searched && !results.length && <Typography.Paragraph className="bulk-search-note">未找到已有 PN，请检查输入；如需新建，可到商品页确认建档后再搜索。</Typography.Paragraph>}
        {!!results.length && <><ul className="bulk-pn-results" aria-label="PN 搜索结果">{results.map((pn) => <li key={pn.id} aria-label={`归档到 ${pn.pn_display}`} onDragOver={(event) => { if (event.dataTransfer.types.includes(DRAG_TYPE)) { event.preventDefault(); event.dataTransfer.dropEffect = "move"; } }} onDrop={(event) => dropOnTarget(event, pn)}><Button block type={target?.id === pn.id ? "primary" : "default"} onClick={() => setTarget(pn)}><span className="pn-text">{pn.pn_display}</span>{pn.brand && <span> · {pn.brand}</span>}</Button></li>)}</ul>{resultTotal > results.length && <Typography.Paragraph type="secondary">已显示前 20 项，请输入更完整的 PN 缩小范围。</Typography.Paragraph>}</>}
        <div className={`bulk-pn-target${targetActive ? " is-active" : ""}`} onDragOver={(event) => { if (target && event.dataTransfer.types.includes(DRAG_TYPE)) { event.preventDefault(); event.dataTransfer.dropEffect = "move"; setTargetActive(true); } }} onDragLeave={() => setTargetActive(false)} onDrop={(event) => dropOnTarget(event)} aria-label="PN 归档区域">
          {target ? <><Typography.Text type="secondary">归档到</Typography.Text><Typography.Title level={3} className="pn-text">{target.pn_display}</Typography.Title><Typography.Paragraph type="secondary">把待归类照片拖到这里，或使用下方按钮。</Typography.Paragraph><Button type="primary" disabled={!checkedIds.length} onClick={() => assign(checkedIds)}>归档已选 {checkedIds.length} 张</Button></> : <Typography.Paragraph type="secondary">先搜索并选择一个已有 PN，再拖入照片或归档勾选项。</Typography.Paragraph>}
        </div>
      </Card>
    </div>
    <Card title="逐文件进度" className="bulk-progress-card">
      {items.length ? <ul className="bulk-progress-list" aria-label="逐文件上传进度">{items.map((item) => <li key={item.id}>
        <div><span className="bulk-filename">{item.relativePath}</span>{item.pn && <Link to={`/pn/${item.pn.id}`} className="bulk-file-pn">{item.pn.pn_display}</Link>}</div>
        <div><Tag color={item.stage === "failed" ? "red" : ["done", "duplicate"].includes(item.stage) ? "green" : "default"}>{statusLabel(item)}</Tag>{item.error && <div className="bulk-item-error" role="alert">{item.error}</div>}</div>
        {item.stage === "failed" && item.retryable && <Button size="small" onClick={() => queue.current?.retry(item.id)} aria-label={`重试 ${item.relativePath}`}>重试</Button>}
      </li>)}</ul> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="选择文件后在这里查看结果" />}
    </Card>
  </>;
}
