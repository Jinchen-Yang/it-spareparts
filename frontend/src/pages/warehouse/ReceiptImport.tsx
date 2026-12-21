import { useRef, useState } from "react";
import { Alert, Button, Drawer, Input } from "antd";
import { ApiError, receiveWarehouse, type WarehouseReceipt } from "../../api";
import { gradeLabel, locationCode, message, validateSerials } from "./stock";

const requiredColumns = "PN\t档位\t库位\t数量";
const header = requiredColumns + "\tSN";
const template = "data:text/tab-separated-values;charset=utf-8," + encodeURIComponent("\uFEFF" + header + "\r\n");
const fileLimit = 2 * 1024 * 1024;
const uuidFormat = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

// 当前页可在内存中保留草稿。刷新时只恢复账号对应的请求号和摘要。
export interface PendingReceipt {
  request_id: string;
  digest: string;
  draft?: WarehouseReceipt;
}

function storageKey(adminId: string) {
  return "shop:warehouse:receipt:v1:" + adminId;
}

export function readPendingReceipt(adminId: string): PendingReceipt | null {
  if (!adminId) return null;
  try {
    const saved = sessionStorage.getItem(storageKey(adminId));
    if (!saved) return null;
    const { request_id, digest } = JSON.parse(saved);
    if (typeof request_id === "string" && uuidFormat.test(request_id) &&
      typeof digest === "string" && /^[0-9a-f]{64}$/.test(digest)) return { request_id, digest };
  } catch { /* 禁用存储或缓存损坏时仍可手动输入原单号。 */ }
  return null;
}

export function forgetPendingReceipt(adminId: string, requestId: string) {
  // 先发请求迟到的回执不能清掉另一张单。
  if (readPendingReceipt(adminId)?.request_id !== requestId) return;
  try { sessionStorage.removeItem(storageKey(adminId)); } catch { /* 浏览器存储不可用。 */ }
}

async function receiptDigest(receipt: WarehouseReceipt) {
  const bytes = new TextEncoder().encode(JSON.stringify(receipt));
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

// 和后端 normalize_pn 一致，保留 PN 内部空格及后缀。
const pnKey = (pn: string) => pn.replace(/[‐‑‒–—―−﹘﹣－]/g, "-").replace(/\s+/g, " ").toUpperCase();

export function parseReceipts(text: string): WarehouseReceipt["lines"] {
  if (text.length > fileLimit || /[\0\uFFFD]/.test(text)) throw new Error("明细太长或包含乱码，请检查文件编码。");
  const rows = text.replace(/^\uFEFF/, "").split(/\r\n?|\n/).filter((row) => row.trim());
  if (rows[0]?.trim() === header || rows[0]?.trim() === requiredColumns) rows.shift();
  if (!rows.length) throw new Error("请至少填入 1 行入库明细。");
  if (rows.length > 100) throw new Error("每批最多 100 行，请分批入库。");

  let totalSerials = 0;
  const seen = new Map<string, Set<string>>();
  return rows.map((row, i) => {
    const at = "第 " + (i + 1) + " 行 · ";
    const cells = row.split("\t").map((value) => value.trim());
    if (cells.length < 4 || cells.length > 5) throw new Error(at + "请按模板粘贴 4 或 5 列，列间用制表符分隔。");
    const [pn, rawGrade, bin, rawQuantity, rawSerials] = cells;
    if (!pn || pn.length > 256) throw new Error(at + "主 PN 须为 1–256 个字符。");
    const grade = rawGrade === "好件" || rawGrade === "good" ? "good" : rawGrade === "坏件" || rawGrade === "bad" ? "bad" : null;
    if (!grade) throw new Error(at + "档位请填好件或坏件。");
    const location = locationCode(bin);
    if (!location || location.length > 80) throw new Error(at + "库位须为 1–80 个字符。");
    const quantity = Number(rawQuantity);
    if (!/^\d+$/.test(rawQuantity) || quantity < 1 || quantity > 399960) throw new Error(at + "数量须为 1 到 399960 的整数。");
    const serials = rawSerials ? rawSerials.split(/[,，、]/).map((sn) => sn.trim()) : [];
    const issue = serials.length && validateSerials(serials, quantity);
    if (issue) throw new Error(at + issue);
    if (serials.some((sn) => !sn)) throw new Error(at + "请检查空白 SN。");
    totalSerials += serials.length;
    if (totalSerials > 2000) throw new Error(at + "每批最多 2000 个 SN，请分批入库。");
    const key = pnKey(pn);
    const prior = seen.get(key);
    if (prior && Boolean(prior.size) !== Boolean(serials.length)) throw new Error(at + "同一 PN 的好坏两档请统一按数量或逐件 SN 入库。");
    const codes = prior ?? new Set<string>();
    for (const sn of serials) {
      if (codes.has(sn)) throw new Error(at + "同一 PN 的 SN 重复，请核对。");
      codes.add(sn);
    }
    seen.set(key, codes);
    return { pn, grade, location, quantity, serials };
  });
}

// Excel 的 Unicode 文本为带 BOM 的 UTF-16。未知编码禁止以替换字符入账。
function readText(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("读取文件失败，请重新选择。"));
    reader.onload = () => {
      const bytes = new Uint8Array(reader.result as ArrayBuffer);
      const encoding = bytes[0] === 255 && bytes[1] === 254 ? "utf-16le"
        : bytes[0] === 254 && bytes[1] === 255 ? "utf-16be" : "utf-8";
      try { resolve(new TextDecoder(encoding, { fatal: true }).decode(bytes)); }
      catch { reject(new Error("请另存为 UTF-8 或 Unicode 文本，也可直接从 Excel 复制粘贴。")); }
    };
    reader.readAsArrayBuffer(file);
  });
}

const count = (lines: WarehouseReceipt["lines"]) => lines.reduce((sum, line) => sum + line.quantity, 0);

function Preview({ receipt, retry }: { receipt: WarehouseReceipt; retry: boolean }) {
  const { lines } = receipt;
  const hold = count(lines.filter((line) => line.location === "HOLD"));
  return <>
    <Alert type="warning" showIcon message={`共 ${lines.length} 行 · 增加 ${count(lines)} 件 · 其中待检 ${hold} 件`}
      description={retry ? "请核对原单号及明细。原单已入账时不会重复增加库存，尚未入账时将按本次内容提交。"
        : "本次将增加库存，整批一起入账。请确认数量以及新 PN 的追踪方式。"} />
    <div>备注　{receipt.notes}</div>
    <div className="wh-note">单号　{receipt.request_id}</div>
    {lines.map((line, index) => <section className="wh-block" key={index}>
      <h3>{index + 1} · {line.pn} · {gradeLabel[line.grade]}</h3>
      <div>{line.quantity} 件 → {line.location}{line.location === "HOLD" && "（待检）"}
        {line.serials.length ? " · 逐件追踪" : " · 按数量管理"}</div>
      {line.serials.length > 0 && <details>
        <summary>查看 {line.serials.length} 个 SN</summary>
        {line.serials.join("、")}
      </details>}
    </section>)}
  </>;
}

const pendingMessage = "入库结果待核对。请重试原请求，或记下单号核对库存流水。请勿另建单重复入库。";

export function ReceiptImport({ adminId, pending, onClose, onSuccess }: {
  adminId: string;
  pending: PendingReceipt | null;
  onClose: (pending: PendingReceipt | null) => void;
  onSuccess: (text: string) => void;
}) {
  const [text, setText] = useState("");
  const [notes, setNotes] = useState("");
  const [originalId, setOriginalId] = useState(pending?.request_id ?? "");
  const [preview, setPreview] = useState<PendingReceipt | null>(pending);
  const receipt = preview?.draft;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(pending?.draft ? pendingMessage : "");
  const [uncertain, setUncertain] = useState(Boolean(pending?.draft));
  const retry = uncertain || Boolean(originalId.trim());
  const close = () => onClose(uncertain ? preview : pending);
  const input = useRef<HTMLInputElement>(null);
  const working = useRef(false);

  async function loadFile(file: File) {
    if (working.current) return;
    if (!/\.(tsv|txt)$/i.test(file.name) || file.size > fileLimit) {
      setError("请选择 2 MB 以内的 TSV 或制表符分隔的 TXT 文件。Excel 可直接复制粘贴。");
      return;
    }
    working.current = true;
    setBusy(true);
    setError("");
    try { setText(await readText(file)); }
    catch (e) { setError(message(e)); }
    finally { working.current = false; setBusy(false); }
  }

  async function submit() {
    if (working.current) return;
    setError("");
    if (!receipt || !preview) {
      if (!notes.trim()) { setError("请填写入库备注。"); return; }
      const id = originalId.trim().toLowerCase();
      if (id && !uuidFormat.test(id)) { setError("原单号格式错误，请填写完整 UUID。"); return; }
      working.current = true;
      setBusy(true);
      try {
        const draft = { request_id: id || crypto.randomUUID(), notes: notes.trim(), lines: parseReceipts(text) };
        const digest = await receiptDigest(draft);
        if (pending && digest !== pending.digest) {
          setError("明细或备注与原单不一致，请核对行序、PN、档位、库位、数量、SN 和备注。");
          return;
        }
        setPreview({ request_id: draft.request_id, digest, draft });
      }
      catch (e) { setError(message(e)); }
      finally { working.current = false; setBusy(false); }
      return;
    }
    working.current = true;
    setBusy(true);
    try {
      // 在发请求前同步暂存，覆盖请求在途时离开页面的情况。绝不存入 draft。
      let saved = true;
      try {
        sessionStorage.setItem(storageKey(adminId), JSON.stringify({ request_id: receipt.request_id, digest: preview.digest }));
      } catch { saved = false; }
      if (!saved) setError("浏览器无法暂存，请记下原单号以便手动重试。");
      const result = await receiveWarehouse(receipt);
      if (result.request_id !== receipt.request_id || result.lines !== receipt.lines.length || result.quantity !== count(receipt.lines)
        || typeof result.replayed !== "boolean") throw new Error("入库回执与确认明细不一致。");
      const done = result.replayed ? "此单已入库，未重复计入" : "批量入库成功";
      forgetPendingReceipt(adminId, receipt.request_id);
      onSuccess(`${done} · ${result.lines} 行 · ${result.quantity} 件 · 单号 ${result.request_id}`);
    } catch (e) {
      if (!(e instanceof ApiError) || !e.status || e.status === 408 || e.status >= 500) {
        setUncertain(true);
        setError(pendingMessage + (readPendingReceipt(adminId) ? "" : "浏览器未暂存，请记下原单号，重新打开后手动填写。"));
      } else if (uncertain || pending) {
        setUncertain(true);
        setError(message(e) + "。请按原单号核对库存流水。");
      } else {
        forgetPendingReceipt(adminId, receipt.request_id);
        setPreview(null);
        setUncertain(false);
        setError(message(e));
      }
    } finally { working.current = false; setBusy(false); }
  }

  return <Drawer open title={receipt ? "核对批量入库" : "批量入库"} width={580}
    onClose={close} maskClosable={false} closable={!busy} keyboard={!busy}
    footer={<div className="wh-actions">
      {receipt && !uncertain
        ? <Button disabled={busy} onClick={() => { setPreview(null); setError(""); }}>返回修改</Button>
        : <Button disabled={busy} onClick={close}>{uncertain ? "关闭并核对" : "取消"}</Button>}
      <Button type="primary" disabled={busy} loading={busy} onClick={() => void submit()}>
        {receipt ? retry ? "重试原请求" : "确认入库" : "核对明细"}
      </Button>
    </div>}>
    <div className="wh-form">
      {error && <Alert showIcon type={uncertain ? "warning" : "error"} message={error} />}
      {receipt ? <Preview receipt={receipt} retry={retry} /> : <>
        {pending && <Alert type="warning" showIcon message="已找回待核对的原单号"
          description="请按原顺序填入相同明细和备注，核对后重试。此标签页只保存单号和摘要。" />}
        <div className="wh-actions">
          <a download="批量入库模板.tsv" href={template}>下载模板（TSV）</a>
          <Button disabled={busy} onClick={() => input.current?.click()}>导入文件</Button>
          <input hidden ref={input} type="file" accept=".tsv,.txt" aria-label="选择入库文件" disabled={busy}
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) void loadFile(file);
            }} />
        </div>
        <div>Excel 中把 PN 和 SN 列设为文本，再复制多行粘贴，或导入制表符分隔的 TSV、TXT。每批最多 100 行。</div>
        <label className="wh-field">主 PN　档位　库位　数量　SN（选填）
          <Input.TextArea rows={7} disabled={busy} value={text} aria-label="入库明细"
            placeholder={"001AB\t好件\tA1\t3\nB-02\t坏件\tHOLD\t2\t01,02"}
            onChange={(e) => { setText(e.target.value); setError(""); }} />
        </label>
        <div className="wh-note">填好件或坏件。HOLD 为待检库位。多个 SN 用逗号分开，每件一个，每行最多 500 个，每批最多 2000 个。</div>
        <label className="wh-field">入库备注
          <Input aria-label="入库备注" maxLength={300} value={notes} disabled={busy} placeholder="例如到货单号或收货原因"
            onChange={(e) => setNotes(e.target.value)} />
        </label>
        <label className="wh-field">原单号（仅重试时填写）
          <Input aria-label="原单号" autoComplete="off" value={originalId} disabled={busy || !!pending}
            placeholder="新入库请留空，重试请粘贴原单号"
            onChange={(e) => { setOriginalId(e.target.value); setError(""); }} />
        </label>
        <Alert type="info" showIcon message="请用商品档案中的主 PN"
          description="未绑定且两档库存都为零时，填写 SN 将开启逐件追踪，留空则按数量管理。两档共用追踪方式。已有原库存请先绑定并核对期初。" />
      </>}
    </div>
  </Drawer>;
}
