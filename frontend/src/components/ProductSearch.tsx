import { useEffect, useId, useRef, useState } from "react";
import { Input } from "antd";
import { suggestPn, type PnSuggestion } from "../api";
import { categoryLabel, shortSpecs } from "./productValues";

interface Props {
  id?: string;
  value?: string;
  label?: string;
  suggestionLabel?: string;
  disabled?: boolean;
  limit?: number;
  excludeId?: string;
  onChange?: (value: string) => void;
  onSearch?: (value: string) => void;
  onResults?: (items: PnSuggestion[]) => void;
  onSelect: (pn: PnSuggestion) => void;
}

export default function ProductSearch({ id, value = "", label, suggestionLabel = "商品搜索建议", disabled = false, limit = 8, excludeId, onChange, onSearch, onResults, onSelect }: Props) {
  const listId = useId();
  const [items, setItems] = useState<PnSuggestion[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [composing, setComposing] = useState(false);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [searched, setSearched] = useState(false);
  const edited = useRef(false);
  const composition = useRef(false);
  const callbacks = useRef({ onSearch, onSelect, onResults }); callbacks.current = { onSearch, onSelect, onResults };
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const request = useRef<AbortController>();

  useEffect(() => {
    clearTimeout(timer.current); request.current?.abort();
    setItems([]); setActive(-1); setFailed(false); setLoading(false); setSearched(false);
    callbacks.current.onResults?.([]);
    if (disabled || composing || !edited.current) return;
    const controller = new AbortController(); request.current = controller;
    timer.current = setTimeout(() => {
      edited.current = false;
      const q = value.trim();
      callbacks.current.onSearch?.(q);
      if (!q) { setOpen(false); return; }
      setLoading(true);
      suggestPn(q, controller.signal, limit).then((result) => {
        if (controller.signal.aborted) return;
        const candidates = result.items.slice(0, limit);
        setItems(candidates); setSearched(true); callbacks.current.onResults?.(candidates);
      }).catch(() => { if (!controller.signal.aborted) setFailed(true); })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 200);
    return () => { clearTimeout(timer.current); controller.abort(); };
  }, [value, composing, disabled, limit]);

  useEffect(() => {
    if (open && active >= 0) document.getElementById(`${listId}-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [active, open, listId]);

  function select(pn: PnSuggestion) {
    if (disabled || pn.id === excludeId) return;
    edited.current = false; clearTimeout(timer.current); request.current?.abort(); setOpen(false);
    callbacks.current.onSelect(pn);
  }
  function move(direction: 1 | -1) {
    setOpen(true);
    setActive((index) => {
      for (let step = 1; step <= items.length; step += 1) {
        const next = ((index < 0 ? (direction === 1 ? -1 : 0) : index) + direction * step + items.length) % items.length;
        if (items[next].id !== excludeId) return next;
      }
      return -1;
    });
  }
  const expanded = !disabled && open && !!value.trim() && (searched || loading || failed);
  return <div className="product-search">
    <Input id={id} aria-label={label} value={value} disabled={disabled} maxLength={256} allowClear placeholder="实收/下单 PN、描述、品牌、参数" role="combobox" aria-autocomplete="list" aria-expanded={expanded} aria-controls={listId} aria-activedescendant={expanded && active >= 0 ? `${listId}-${active}` : undefined}
      onChange={(event) => { edited.current = true; setOpen(true); onChange?.(event.target.value); }}
      onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}
      onCompositionStart={() => { composition.current = true; setComposing(true); }}
      onCompositionEnd={(event) => { composition.current = false; edited.current = true; onChange?.(event.currentTarget.value); setComposing(false); }}
      onKeyDown={(event) => {
        if (composition.current || event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key === "ArrowDown" && items.length) { event.preventDefault(); move(1); }
        if (event.key === "ArrowUp" && items.length) { event.preventDefault(); move(-1); }
        if (event.key === "Escape") { setOpen(false); setActive(-1); }
        if (event.key === "Enter") {
          event.preventDefault();
          if (expanded && active >= 0) select(items[active]);
          else if (callbacks.current.onSearch) {
            edited.current = false; clearTimeout(timer.current); request.current?.abort(); setOpen(false); callbacks.current.onSearch(value.trim());
          }
        }
      }} />
    {expanded && <div className="product-suggestions">
      <ul id={listId} role="listbox" aria-label={suggestionLabel}>
        {items.map((pn, index) => <li key={pn.id} id={`${listId}-${index}`} role="option" aria-selected={active === index} aria-disabled={pn.id === excludeId || undefined} onMouseDown={(event) => event.preventDefault()} onMouseEnter={() => setActive(pn.id === excludeId ? -1 : index)} onClick={() => select(pn)}>
          <strong>{pn.pn_display}</strong><span>{pn.display_summary || pn.summary || "描述待补充"}</span>
          <small>{[pn.brand, categoryLabel(pn.category_major), shortSpecs(pn.specs)].filter(Boolean).join(" · ")}</small>
          {!!pn.matched_ordered_pns?.length && <small>匹配下单 PN：{pn.matched_ordered_pns.join("、")}</small>}
          {pn.id === excludeId && <small>已在另一侧选择</small>}
        </li>)}
      </ul>
      {loading && <div role="status" className="search-message">正在查找…</div>}
      {failed && <div role="status" className="search-message">{onSearch ? "联想暂不可用，可查看下方搜索结果" : "联想暂不可用，请修改关键词重试"}</div>}
      {searched && !items.length && <div role="status" className="search-message">未找到已有 PN，请换个关键词</div>}
      {!!items.length && <div className="search-message">{onSearch ? "↑ ↓ 选择，回车打开；未选择时回车查看完整结果" : `最多显示前 ${limit} 项；↑ ↓ 选择，回车确认 PN`}</div>}
    </div>}
  </div>;
}
