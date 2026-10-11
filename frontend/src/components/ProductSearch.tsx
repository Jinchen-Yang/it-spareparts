import { useEffect, useId, useRef, useState } from "react";
import { Input } from "antd";
import { suggestPn, type PnSuggestion } from "../api";
import { categoryLabel, shortSpecs } from "./productValues";

interface Props {
  id?: string;
  value?: string;
  onChange?: (value: string) => void;
  onSearch: (value: string) => void;
  onSelect: (pn: PnSuggestion) => void;
}

export default function ProductSearch({ id, value = "", onChange, onSearch, onSelect }: Props) {
  const listId = useId();
  const [items, setItems] = useState<PnSuggestion[]>([]);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(-1);
  const [composing, setComposing] = useState(false);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const edited = useRef(false);
  const composition = useRef(false);
  const callbacks = useRef({ onSearch, onSelect }); callbacks.current = { onSearch, onSelect };
  const timer = useRef<ReturnType<typeof setTimeout>>();
  const request = useRef<AbortController>();

  useEffect(() => {
    clearTimeout(timer.current); request.current?.abort();
    setItems([]); setActive(-1); setFailed(false); setLoading(false);
    if (composing || !edited.current) return;
    const controller = new AbortController(); request.current = controller;
    timer.current = setTimeout(() => {
      edited.current = false;
      const q = value.trim();
      callbacks.current.onSearch(q);
      if (!q) { setOpen(false); return; }
      setLoading(true);
      suggestPn(q, controller.signal).then((result) => {
        if (!controller.signal.aborted) setItems(result.items.slice(0, 8));
      }).catch(() => { if (!controller.signal.aborted) setFailed(true); })
        .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    }, 200);
    return () => { clearTimeout(timer.current); controller.abort(); };
  }, [value, composing]);

  useEffect(() => {
    if (open && active >= 0) document.getElementById(`${listId}-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [active, open, listId]);

  function select(pn: PnSuggestion) {
    edited.current = false; clearTimeout(timer.current); request.current?.abort(); setOpen(false);
    callbacks.current.onSelect(pn);
  }
  const expanded = open && !!value.trim() && (items.length > 0 || loading || failed);
  return <div className="product-search">
    <Input id={id} value={value} maxLength={256} allowClear placeholder="实收/下单 PN、描述、品牌、参数" role="combobox" aria-autocomplete="list" aria-expanded={expanded} aria-controls={listId} aria-activedescendant={expanded && active >= 0 ? `${listId}-${active}` : undefined}
      onChange={(event) => { edited.current = true; setOpen(true); onChange?.(event.target.value); }}
      onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}
      onCompositionStart={() => { composition.current = true; setComposing(true); }}
      onCompositionEnd={(event) => { composition.current = false; edited.current = true; onChange?.(event.currentTarget.value); setComposing(false); }}
      onKeyDown={(event) => {
        if (composition.current || event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key === "ArrowDown" && items.length) { event.preventDefault(); setOpen(true); setActive((index) => (index + 1) % items.length); }
        if (event.key === "ArrowUp" && items.length) { event.preventDefault(); setOpen(true); setActive((index) => (index - 1 + items.length) % items.length); }
        if (event.key === "Escape") { setOpen(false); setActive(-1); }
        if (event.key === "Enter") {
          event.preventDefault();
          if (expanded && active >= 0) select(items[active]);
          else { edited.current = false; clearTimeout(timer.current); request.current?.abort(); setOpen(false); callbacks.current.onSearch(value.trim()); }
        }
      }} />
    {expanded && <div className="product-suggestions">
      <ul id={listId} role="listbox" aria-label="商品搜索建议">
        {items.map((pn, index) => <li key={pn.id} id={`${listId}-${index}`} role="option" aria-selected={active === index} onMouseDown={(event) => event.preventDefault()} onMouseEnter={() => setActive(index)} onClick={() => select(pn)}>
          <strong>{pn.pn_display}</strong><span>{pn.display_summary || pn.summary || "描述待补充"}</span>
          <small>{[pn.brand, categoryLabel(pn.category_major), shortSpecs(pn.specs)].filter(Boolean).join(" · ")}</small>
          {!!pn.matched_ordered_pns?.length && <small>匹配下单 PN：{pn.matched_ordered_pns.join("、")}</small>}
        </li>)}
      </ul>
      {loading && <div role="status" className="search-message">正在查找…</div>}
      {failed && <div role="status" className="search-message">联想暂不可用，可查看下方搜索结果</div>}
      {!!items.length && <div className="search-message">↑ ↓ 选择，回车打开；未选择时回车查看完整结果</div>}
    </div>}
  </div>;
}
