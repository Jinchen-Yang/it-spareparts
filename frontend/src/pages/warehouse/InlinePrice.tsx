import { useEffect, useId, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Button, Input } from "antd";
import { ApiError, type WarehouseSku } from "../../api";
import { gradeLabel, message, money, parsePrice } from "./stock";

interface Props {
  pn: string;
  sku: WarehouseSku;
  saving: boolean;
  save: (base: WarehouseSku, cents: number) => Promise<void>;
}

export function InlinePrice({ pn, sku, saving, save }: Props) {
  const cache = useQueryClient();
  const noteId = useId();
  // 锁定开始编辑时的价格、选图和版本。轮询不能把草稿自动变成对新版本的修改。
  const [draft, setDraft] = useState<{ base: WarehouseSku; text: string } | null>(null);
  const [error, setError] = useState("");
  const [conflict, setConflict] = useState(false);
  const [saved, setSaved] = useState(false);
  const changed = draft && draft.base.offer_version !== sku.offer_version;
  const label = pn + " " + gradeLabel[sku.grade] + "默认售价（元）";
  const cents = parsePrice(draft?.text ?? "");
  const valid = cents !== null && !Number.isNaN(cents);

  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setSaved(false), 1800);
    return () => clearTimeout(timer);
  }, [saved]);

  function cancel() {
    setDraft(null);
    setError("");
    setConflict(false);
  }

  async function commit(useLatest = false) {
    if (!draft || saving || (conflict && !useLatest)) return;
    const base = useLatest ? sku : draft.base;
    if (cents === base.price_cents) {
      cancel();
      return true;
    }
    if (cents === null) return setError("请输入售价。清空请到「资料与售价」。");
    if (Number.isNaN(cents)) return setError("请输入 0.01 至 1000000 元，最多两位小数。");
    if (changed && !useLatest) {
      setConflict(true);
      setError("价格或选图已更新，请核对。");
      return;
    }
    setError("");
    setConflict(false);
    if (useLatest) setDraft({ ...draft, base });
    try {
      await save(base, cents);
      cancel();
      setSaved(true);
      return true;
    } catch (e) {
      setError(message(e));
      if (e instanceof ApiError && e.status === 409) {
        setConflict(true);
        void cache.invalidateQueries({ queryKey: ["warehouse"] });
      }
    }
  }

  async function enter(input: HTMLInputElement) {
    // 连续录价时跳过流水等按钮。等待期间手动切换焦点的，保持用户的选择。
    if (!await commit() || document.activeElement !== input) return;
    const fields = Array.from(input.closest(".wh-list")?.querySelectorAll<HTMLInputElement>(".wh-price input") ?? []);
    fields[fields.indexOf(input) + 1]?.focus();
  }

  return <div className="wh-price">
    <Input prefix="¥" aria-label={label} aria-describedby={noteId} aria-invalid={!!error}
      inputMode="decimal" enterKeyHint="next" placeholder="未定价"
      className={saved ? "wh-saved" : undefined} status={error ? "error" : undefined}
      value={draft?.text ?? money(sku.price_cents)} readOnly={saving}
      onFocus={(e) => {
        e.target.select();
        setSaved(false);
        setDraft((d) => d ?? { base: sku, text: money(sku.price_cents) });
      }}
      onChange={(e) => {
        setDraft({ base: draft?.base ?? sku, text: e.target.value });
        if (!conflict) setError("");
        setSaved(false);
      }}
      onKeyDown={(e) => {
        if (saving || e.nativeEvent.isComposing) return;
        if (e.key === "Escape") cancel();
        if (e.key === "Enter") {
          e.preventDefault();
          void enter(e.currentTarget);
        }
      }}
      onBlur={() => { if (!error) void commit(); }}
    />
    <span className="wh-feedback" role="status" id={error ? undefined : noteId}>
      {saving ? "保存中…" : saved ? "已保存" : ""}
    </span>
    {error && <div className="wh-price-error" role="alert" id={noteId}>
      {error}
      {conflict && changed && <>
        <div>最新价 {sku.price_cents === null ? "未定价" : "¥" + money(sku.price_cents)}，保留最新选图。</div>
        <Button size="small" onClick={() => void commit(true)}>保存输入价</Button>
      </>}
      {!conflict && valid && <Button size="small" onClick={() => void commit()}>重试</Button>}
      <Button size="small" onClick={cancel}>撤销</Button>
    </div>}
  </div>;
}
