import { useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Alert, Button, Checkbox, Drawer, Empty, Input, Pagination, Radio, Spin, Tag } from "antd";
import { ApiError, type Grade } from "../../api";
import {
  getHandoff, listHandoffs, receiveHandoff, rejectHandoff, type ReceiveInput, type ReturnHandoff,
} from "../../api/returnHandoffs";
import { usePageCache } from "../../cache/PageCache";
import { dateLabel, gradeLabel, message, serialList, validateSerials } from "./stock";

const labels = { pending: "待收", partial: "部分核收", received: "已收齐", rejected: "已拒收", withdrawn: "已撤回" };
type Review = { request_id: string; version: number } | ReceiveInput;

function Summary({ row }: { row: ReturnHandoff }) {
  return <>
    <div className="wh-toolbar">
      <h3>{row.pn} · {row.condition || "件况待核"}</h3>
      <Tag color={row.status === "pending" ? "blue" : "default"}>{labels[row.status]}</Tag>
    </div>
    <div>交接 {row.qty} 件 · 已收 {row.received_qty} 件 · {row.status === "rejected"
      ? `拒收 ${row.qty - row.received_qty} 件` : `待收 ${row.remaining_qty} 件`}</div>
    <div className="wh-note">交接单 {row.handoff_id}<br />更新于 {dateLabel(row.updated_at)}</div>
  </>;
}

export function ReturnHandoffs({ open, onClose, localStock }: {
  open: boolean; onClose: () => void; localStock: boolean;
}) {
  const [all, setAll] = useState(false);
  const [page, setPage] = useState(1);
  const [row, setRow] = useState<ReturnHandoff>();
  const [quantity, setQuantity] = useState("");
  const [grade, setGrade] = useState<Grade>();
  const [codes, setCodes] = useState("");
  const [review, setReview] = useState<Review>();
  const [busy, setBusy] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const [latest, setLatest] = useState<ReturnHandoff>();
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const writing = useRef(false);
  const list = useQuery({
    queryKey: ["return-handoffs", all, page], enabled: open && !row, staleTime: 0, gcTime: 0,
    queryFn: ({ signal }) => listHandoffs(all ? "all" : "open", page, signal),
  }, usePageCache());
  const data = list.isError ? undefined : list.data;

  function reset() {
    setRow(undefined);
    setQuantity("");
    setCodes("");
    setGrade(undefined);
    setError("");
    setLatest(undefined);
    setReview(undefined);
    setUncertain(false);
  }

  function preview(item: ReturnHandoff, receive: boolean) {
    setSuccess("");
    setError("");
    const common = { version: item.version, request_id: crypto.randomUUID() };
    if (receive) {
      const max = Math.min(item.remaining_qty, item.tracked ? 500 : 399960);
      const qty = Number(quantity);
      if (!/^\d+$/.test(quantity) || qty < 1 || qty > max) {
        setError(`请输入正整数，本次最多核收 ${max} 件。`);
        return;
      }
      if (!grade) { setError("请按实物选择好件或坏件。"); return; }
      const serials = item.tracked ? serialList(codes) : [];
      const problem = item.tracked && validateSerials(serials, qty);
      if (problem) { setError(problem); return; }
      setReview({ ...common, quantity: qty, grade, serials });
    } else {
      setRow(item);
      setReview(common);
    }
  }

  async function check(id: string) {
    setLatest(undefined);
    try {
      const result = await getHandoff(id);
      setLatest(result);
      setError("");
    } catch (reason) {
      setError("原单回查失败，请重新核对。" + message(reason));
    }
  }

  async function submit() {
    if (!row || !review || busy || writing.current || (uncertain && !latest)) return;
    writing.current = true;
    setBusy(true);
    setError("");
    try {
      const result = "quantity" in review
        ? await receiveHandoff(row.handoff_id, review)
        : await rejectHandoff(row.handoff_id, review);
      const action = "quantity" in review
        ? `核收 ${review.quantity} 件至 HOLD · 累计已收 ${result.received_qty} 件`
        : `已拒收 ${row.remaining_qty} 件 · 保留已收 ${result.received_qty} 件`;
      setSuccess(`${result.replayed ? "已核对原请求 · " : ""}${action} · 交接单 ${row.handoff_id}`);
      reset();
    } catch (reason) {
      // 以原单查询结果复核，不能将列表中消失的单据当作成功。
      if (reason instanceof ApiError && reason.status >= 400 && reason.status < 500 && reason.status !== 408) {
        const fresh = await getHandoff(row.handoff_id).catch(() => null);
        reset();
        setError(message(reason) + (fresh ? ` · 最新状态：${labels[fresh.status]}，待收 ${fresh.remaining_qty} 件` : " · 回查失败，请刷新核实。"));
      } else {
        setUncertain(true);
        await check(row.handoff_id);
      }
    } finally {
      writing.current = false;
      setBusy(false);
    }
  }

  return <Drawer title="维保返件交接" open={open} width={520} maskClosable={false} closable={!busy} keyboard={!busy}
    onClose={() => { if (!uncertain) reset(); setSuccess(""); onClose(); }}>
    <div className="wh-form">
      {success && <Alert type="success" showIcon message={success} />}
      {error && <Alert type="error" showIcon message={error} />}
      {!row && <>
        <div className="wh-toolbar">
          <Checkbox checked={all} onChange={(e) => { setAll(e.target.checked); setPage(1); }}>含已结束交接单</Checkbox>
          <Button loading={list.isFetching} onClick={() => void list.refetch()}>刷新交接单</Button>
        </div>
        {!localStock && <Alert type="info" message="仅启用商城本地库房后可核收入库。" />}
        {list.isPending && <Spin />}
        {list.isError && <Alert type="error" message={message(list.error)} showIcon />}
        {data?.items.length === 0 && <Empty description={all ? "暂无返件交接单" : "暂无待收返件"} />}
        {data?.items.map((item) => <article key={item.handoff_id} className="wh-block">
          <Summary row={item} />
          {(item.status === "pending" || item.status === "partial") && item.remaining_qty > 0 && <>
            {localStock && item.tracked == null && <Alert type="warning"
              message="追踪方式待核，请在库房管理核对 PN 关联和期初，完成库存绑定后刷新。" />}
            <div className="wh-actions">
              {localStock && typeof item.tracked === "boolean" && <Button type="primary" disabled={list.isFetching}
                onClick={() => { reset(); setSuccess(""); setRow(item); }}>核收入库</Button>}
              <Button danger disabled={list.isFetching} onClick={() => preview(item, false)}>拒收余量</Button>
            </div>
          </>}
        </article>)}
        {data && (page > 1 || data.total > data.page_size) && <Pagination current={page} pageSize={data.page_size}
          total={data.total} onChange={setPage} showSizeChanger={false} responsive />}
      </>}
      {row && <section className="wh-block"><Summary row={row} /></section>}
      {row && !review && <>
        <Alert type="info" showIcon message="按实物分次核收，全部进入 HOLD 待检库位。"
          description="好件、坏件请分开核收，验收后再移库。" />
        <label className="wh-field">本次核收数量
          <Input inputMode="numeric" value={quantity} maxLength={8} placeholder={`最多 ${Math.min(row.remaining_qty, row.tracked ? 500 : 399960)} 件`}
            onChange={(event) => setQuantity(event.target.value)} />
        </label>
        <div className="wh-field">实物档位
          <Radio.Group aria-label="实物档位" buttonStyle="solid" value={grade} onChange={(event) => setGrade(event.target.value)}>
            <Radio.Button value="good">好件</Radio.Button>
            <Radio.Button value="bad">坏件</Radio.Button>
          </Radio.Group>
        </div>
        {row.tracked && <label className="wh-field">本次 SN · 已填 {serialList(codes).length} 个
          <Input.TextArea aria-label="本次 SN" rows={4} maxLength={51000} value={codes} placeholder="每行一个 SN，最多 500 个"
            onChange={(event) => setCodes(event.target.value)} />
        </label>}
        <div className="wh-actions">
          <Button type="primary" disabled={!localStock} onClick={() => preview(row, true)}>核对入库</Button>
          <Button onClick={reset}>返回列表</Button>
        </div>
      </>}
      {row && review && <>
        {"quantity" in review ? <>
          <Alert type="warning" showIcon message={`核收 ${gradeLabel[review.grade]} ${review.quantity} 件至 HOLD 待检库位`}
            description={`本次核收后剩余 ${row.remaining_qty - review.quantity} 件待收。`} />
          {review.serials.length > 0 && <div className="wh-summary">本次 SN：{review.serials.join("、")}</div>}
        </> : <Alert type="warning" showIcon message={`确认拒收剩余 ${row.remaining_qty} 件？`}
          description={`本单将结束，已收的 ${row.received_qty} 件保留。`} />}
        <span className="wh-note">请求号 {review.request_id}</span>
        {uncertain && <>
          <Alert type="warning" showIcon message="提交结果待核对，请核实原单和库存流水。"
            description="重试沿用原请求号和明细。原请求未生效时会执行本次操作，离开库房页面前请记下请求号。" />
          {latest && <section className="wh-block"><strong>原单最新状态</strong><Summary row={latest} /></section>}
          <Button disabled={busy} onClick={async () => {
            setBusy(true);
            await check(row.handoff_id);
            setBusy(false);
          }}>重新核对原单</Button>
        </>}
        <div className="wh-actions">
          <Button type="primary" loading={busy} disabled={(uncertain && !latest) || ("quantity" in review && !localStock)}
            danger={!("quantity" in review)} onClick={() => void submit()}>
            {uncertain ? "按原请求重试" : "quantity" in review ? "确认核收" : "确认拒收"}
          </Button>
          {uncertain ? <Button disabled={busy || !latest} onClick={reset}>已核对，返回列表</Button>
            : "quantity" in review ? <Button disabled={busy} onClick={() => setReview(undefined)}>返回修改</Button>
            : <Button disabled={busy} onClick={reset}>取消拒收</Button>}
        </div>
      </>}
    </div>
  </Drawer>;
}
