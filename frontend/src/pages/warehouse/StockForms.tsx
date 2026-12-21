import { useRef, useState, type ReactNode } from "react";
import { Alert, Button, Checkbox, Drawer, Input, Radio } from "antd";
import {
  ApiError, bindWarehouse, sendWarehouseCommand,
  type StockAction, type StockOpening, type WarehouseCommand, type WarehousePn, type WarehouseSku,
} from "../../api";
import {
  gradeLabel, locationCode, message, serialList, stockActions, validateMovement, validateSerials,
  type WarehouseSelection,
} from "./stock";

interface Controls {
  onClose: () => void;
  onSuccess: (result: string) => void;
}

function SerialField({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return <label className="wh-field">
    <span>{label} · 已填 {serialList(value).length} 个</span>
    <Input.TextArea aria-label={label} rows={4} maxLength={51000} placeholder="每行一个 SN，最多 500 个" value={value}
      onChange={(e) => onChange(e.target.value)} />
  </label>;
}

// 一次确认冻结一个请求号。请求结果未知时，只能用相同内容查询或重试。
interface Confirmation {
  id: string;
  text: string;
  pendingBinding?: boolean;
  send: () => Promise<string>;
}

function StockForm({ title, children, review, onClose, onSuccess, refresh }: Controls & {
  title: string; children: ReactNode; review: () => Confirmation | string; refresh?: () => Promise<void>;
}) {
  const [confirmed, setConfirmed] = useState<Confirmation | null>(null);
  const [error, setError] = useState("");
  const [uncertain, setUncertain] = useState(false);
  const [busy, setBusy] = useState(false);
  const writing = useRef(false);

  async function submit() {
    if (writing.current || busy) return;
    setError("");
    if (!confirmed) {
      const preview = review();
      if (typeof preview === "string") setError(preview);
      else setConfirmed(preview);
      return;
    }
    writing.current = true;
    setBusy(true);
    try {
      onSuccess(await confirmed.send());
    } catch (e) {
      const unknown = !(e instanceof ApiError) || e.status === 0 || e.status >= 500;
      setUncertain(unknown);
      if (!unknown) setConfirmed(null);
      setError(unknown ? confirmed.pendingBinding
        ? "期初仍待核对。请按原单重试，或等待后台自动核对。"
        : "结果未知。请用原请求重试，或记下单号后核对库存流水，避免重复入账。" : message(e));
    } finally {
      writing.current = false;
      setBusy(false);
    }
  }

  async function reload() {
    if (busy || !refresh) return;
    setBusy(true);
    try {
      await refresh();
      setError("已刷新库存并保留输入，请重新核对。");
    } catch (e) { setError(message(e)); }
    finally { setBusy(false); }
  }

  return <Drawer open title={title} width={512} onClose={onClose} maskClosable={false}
    closable={!busy} keyboard={!busy}
    footer={<div className="wh-actions">
      {confirmed && !uncertain
        ? <Button disabled={busy} onClick={() => { setConfirmed(null); setError(""); }}>返回修改</Button>
        : <Button disabled={busy} onClick={onClose}>{uncertain ? "关闭并核对" : "取消"}</Button>}
      <Button type="primary" loading={busy} onClick={() => void submit()}>
        {uncertain ? "重试原请求" : confirmed ? "确认入账" : "核对操作"}
      </Button>
    </div>}>
    <div className="wh-form">
      {confirmed ? <>
        <h3>请核对本次操作</h3>
        <div className="wh-summary">{confirmed.text}</div>
        <span className="wh-note">{confirmed.pendingBinding ? "本次请求号" : "单号"} {confirmed.id}</span>
      </> : children}
      {error && <Alert showIcon type="warning" message={error}
        action={!confirmed && refresh && <Button disabled={busy} onClick={() => void reload()}>刷新库存</Button>} />}
    </div>
  </Drawer>;
}

export function BindWarehouse({ item, ...controls }: Controls & { item: WarehousePn }) {
  const [tracked, setTracked] = useState(false);
  const [ack, setAck] = useState(false);
  const [locations, setLocations] = useState({ good: "HOLD", bad: "HOLD" });
  const [codes, setCodes] = useState({ good: "", bad: "" });
  const legacy = item.skus.filter((s) => s.qty_on_hand > 0);

  function review() {
    if (item.skus.length !== 2 || item.skus[0].grade === item.skus[1].grade) return "好坏件资料不齐，请先核查 PN。";
    const opening: StockOpening[] = [];
    const lines = [item.pn, tracked ? "逐件追踪 SN" : "按数量管理"];
    if (item.binding_pending) lines.push("按原单重试，服务端将核对原始参数并复用原单号。");
    for (const sku of item.skus) {
      const { grade, qty_on_hand: quantity } = sku;
      const location = locationCode(locations[grade]);
      if (quantity === 0) { lines.push(gradeLabel[grade] + " 0 件"); continue; }
      if (quantity < 0 || quantity > 399960) return "期初件数超出允许范围，请先核查原账。";
      if (!location) return "请填写各档期初库存的库位。";
      const serials = tracked ? serialList(codes[grade]) : [];
      if (tracked) {
        const issue = validateSerials(serials, quantity);
        if (issue) return gradeLabel[grade] + " · " + issue;
        if (opening.some((line) => line.serials.some((sn) => serials.includes(sn)))) return "好件与坏件有相同的 SN。";
      }
      opening.push({ sku_id: sku.sku_id, quantity, location, serials });
      lines.push(`${gradeLabel[grade]} ${quantity} 件 → ${location}${location === "HOLD" ? "（待检）" : ""}`);
      if (tracked) lines.push(serials.join("、"));
    }
    if (legacy.length && !ack) return "请先核对商城原数量与实物件数。";
    const id = crypto.randomUUID();
    return {
      id, pendingBinding: item.binding_pending, text: lines.join("\n"),
      send: async () => {
        await bindWarehouse({ pn_id: item.pn_id, tracked, request_id: id, opening });
        return item.pn + " 已建立两档库存" + (legacy.length ? "，期初已登记，无需重复入库。" : "。");
      },
    };
  }

  return <StockForm {...controls} title={`绑定库存 · ${item.pn}`} review={review}>
    {item.binding_pending && <Alert type="warning" showIcon message="期初待核对"
      description="请按原单填写管理方式、库位和 SN，核对一致后服务端将复用原单号。无法确认原始参数时，请关闭并等待后台自动核对。" />}
    <div>
      <h3>管理方式</h3>
      <Radio.Group aria-label="管理方式" value={tracked} onChange={(e) => { setTracked(e.target.value); setAck(false); }}>
        <Radio value={false}>按数量</Radio><Radio value={true}>逐件追踪 SN</Radio>
      </Radio.Group>
      <p className="wh-note">好坏两档共用此设置，绑定后无法直接更改。{tracked && "每件都需要独立的序列号。"}</p>
    </div>
    {legacy.length > 0 && <Alert showIcon type="warning" message="将原库存登记为期初，数量不可在此修改。"
      description="HOLD 为待检库位，移出后才可售。实物与原账不符时，请暂停绑定并核查原单。" />}
    {item.skus.map(({ grade, qty_on_hand }) => <section key={grade} className="wh-block">
      <h3>{gradeLabel[grade]} · 原库存 {qty_on_hand} 件</h3>
      {qty_on_hand > 0 && <>
        <label className="wh-field">{gradeLabel[grade]}期初库位
          <Input maxLength={80} value={locations[grade]} onChange={(e) => {
            setLocations({ ...locations, [grade]: e.target.value }); setAck(false);
          }} />
        </label>
        {tracked && <SerialField label={gradeLabel[grade] + "期初 SN"} value={codes[grade]} onChange={(v) => {
          setCodes({ ...codes, [grade]: v }); setAck(false);
        }} />}
        {tracked && qty_on_hand > 500 && <Alert type="warning" message="此档超过 500 件，请先核对期初迁移方案，勿改用数量模式绕过追踪。" />}
      </>}
    </section>)}
    {legacy.length > 0 && <Checkbox checked={ack} onChange={(e) => setAck(e.target.checked)}>我已核对原库存、实物件数和库位</Checkbox>}
  </StockForm>;
}

export function StockMovement({ item, sku, reload, ...controls }: Controls & WarehouseSelection & {
  reload: () => Promise<WarehouseSku>;
}) {
  const [balance, setBalance] = useState(sku.balance!);
  const [action, setAction] = useState<StockAction>("receive");
  const [location, setLocation] = useState("");
  const [destination, setDestination] = useState("");
  const [qty, setQty] = useState("");
  const [codes, setCodes] = useState("");
  const [notes, setNotes] = useState("");
  const grade = gradeLabel[sku.grade];
  const opposite = sku.grade === "good" ? "坏件" : "好件";
  const current = balance.locations.find((x) => x.location === locationCode(location));

  function review() {
    const payload: StockOpening = {
      sku_id: sku.sku_id, location: locationCode(location),
      quantity: /^\d+$/.test(qty.trim()) ? Number(qty) : NaN,
      serials: balance.tracked ? serialList(codes) : [],
    };
    const target = locationCode(destination);
    const issue = validateMovement(payload, action, { ...sku, balance }, target);
    if (issue) return issue;
    if (!notes.trim()) return "请填写操作原因或相关单号。";
    const command: WarehouseCommand = {
      ...payload, action, request_id: crypto.randomUUID(), notes: notes.trim(), expected_version: balance.version,
      ...(action === "transfer" && { destination: target }),
    };
    const lines = [item.pn + " · " + grade, `${stockActions[action]} ${payload.quantity} 件 · 库位 ${payload.location}`];
    if (action === "count") lines.push(`该库位从 ${current?.quantity ?? 0} 件调整为 ${payload.quantity} 件`);
    if (action === "transfer") lines.push("移至 " + target + (target === "HOLD" ? "（待检）" : ""));
    if (action === "regrade") lines.push(`${grade}减少 ${payload.quantity} 件，${opposite}增加 ${payload.quantity} 件`);
    if (payload.serials.length) lines.push("SN " + payload.serials.join("、"));
    lines.push("原因或单号 · " + command.notes);
    return {
      id: command.request_id, text: lines.join("\n"),
      send: async () => {
        const result = await sendWarehouseCommand(command);
        return `${item.pn} · ${grade}${stockActions[action]}已登记${result.replayed ? "（已核对原凭证）" : ""} · 单号 ${result.request_id}`;
      },
    };
  }

  return <StockForm {...controls} title={`${item.pn} · ${grade}`} review={review}
    refresh={async () => {
      const next = await reload();
      if (!next.balance) throw new Error("库存未知，请检查连接。");
      setBalance(next.balance);
    }}>
    <div>
      <h3>在手 {balance.on_hand} 件 · 已占用 {balance.reserved} 件 · 可售 {balance.available} 件</h3>
      <Radio.Group optionType="button" buttonStyle="solid" value={action} aria-label="库存操作"
        options={Object.entries(stockActions).map(([value, label]) => ({ value, label }))}
        onChange={(e) => {
          setAction(e.target.value); setQty(""); setCodes(""); setDestination("");
        }} />
    </div>
    <div>
      <label className="wh-field">{action === "transfer" ? "原库位" : "库位"}
        <Input placeholder="扫描或填写库位编号" value={location} onChange={(e) => setLocation(e.target.value)} maxLength={80} />
      </label>
      <div className="wh-bins">{balance.locations.map((bin) =>
        <button type="button" key={bin.location} aria-pressed={bin.location === current?.location}
          onClick={() => setLocation(bin.location)}>
          <strong>{bin.location}</strong>{bin.location === "HOLD" ? "（待检）" : ""} · {bin.quantity} 件{bin.reserved > 0 && ` · 已占 ${bin.reserved}`}
        </button>
      )}</div>
      {current && current.serials.length > 0 && <details><summary>查看该库位的 SN</summary>{current.serials.join("、")}</details>}
      {!balance.locations.length && <span className="wh-note">暂无库存。待检品请先登记在 HOLD。</span>}
    </div>
    {action === "transfer" && <label className="wh-field">目标库位
      <Input placeholder="扫描或填写目标库位编号" maxLength={80} value={destination} onChange={(e) => setDestination(e.target.value)} />
    </label>}
    {action === "regrade" && <Alert type="info" message={`本库位的${grade}将转为${opposite}，两档合计数量不变。`} />}
    {(locationCode(location) === "HOLD" || (action === "transfer" && locationCode(destination) === "HOLD")) &&
      <Alert type="warning" showIcon message="HOLD 为待检库位，不计入可售数量。复核后移到可售库位。" />}
    <label className="wh-field">{action === "count" ? "该库位实盘总数（件）" : "本次件数"}
      <Input inputMode="numeric" value={qty} onChange={(e) => setQty(e.target.value)} maxLength={8}
        placeholder={action === "count" ? "填入清点后的总数，可为 0" : "输入正整数"} />
    </label>
    {balance.tracked && action === "count" && <div className="wh-note">追踪件盘点需核对库位内全部 SN。若有差异，请核实后逐件收发或移库。</div>}
    {balance.tracked && action === "receive" && <div className="wh-note">已出库的追踪件退回时，须按原件况和原 SN 登记到 HOLD。</div>}
    {balance.tracked && <SerialField label={action === "count" ? "实盘全部 SN" : "本次 SN"} value={codes} onChange={setCodes} />}
    <label className="wh-field">操作原因或相关单号
      <Input.TextArea value={notes} onChange={(e) => setNotes(e.target.value)} rows={2} maxLength={300} />
    </label>
  </StockForm>;
}
