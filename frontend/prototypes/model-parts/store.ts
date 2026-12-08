import { useEffect, useRef, useState } from "react";
import { seedCatalog } from "./sample.ts";
import type { Catalog, Evidence, Member } from "./types.ts";

const key = "shop:prototype:model-parts:v1";

type LegacyMember = Pick<Member, "modelId" | "partId"> & Omit<Evidence, "rawPns" | "status"> & { rawPns?: string[] };

function decode(raw: string): Catalog {
  const data = JSON.parse(raw);
  if (![1, 2].includes(data?.version) || !Number.isInteger(data.revision)
    || !Array.isArray(data.models) || !Array.isArray(data.parts)
    || !Array.isArray(data.members) || !Array.isArray(data.pending)) {
    throw new Error("原型数据版本无法读取");
  }
  const strings = (values: unknown) => Array.isArray(values) && values.every(v => typeof v === "string");
  const qty = (value: unknown) => value === null || (typeof value === "number" && Number.isInteger(value) && value >= 0);
  const valid = data.models.every((m: Catalog["models"][number]) => m && strings([m.id, m.name, m.brand]) && strings(m.aliases))
    && data.parts.every((p: Catalog["parts"][number]) => p && strings([p.id, p.pn, p.name, p.category])
      && strings(p.aliases) && strings(p.specs) && qty(p.good) && qty(p.bad))
    && data.pending.every((p: Catalog["pending"][number]) => p && strings([p.id, p.modelId, p.rawPn, p.source, p.position, p.condition])
      && ["unknown", "ambiguous"].includes(p.reason) && strings(p.candidateIds));
  if (!valid) throw new Error("原型档案结构无法读取");
  if (data.version === 1) {
    const members = data.members.map((m: LegacyMember): Member => {
      if (!m || !strings([m.modelId, m.partId, m.position, m.condition, m.source]) || !(m.rawPns === undefined || strings(m.rawPns))) {
        throw new Error("旧版机型资料无法读取");
      }
      // 旧版可能把多次核定的来源、部位和配置拼入一行，原浏览器数据无法还原对应关系。
      return { modelId: m.modelId, partId: m.partId, evidence: [{ rawPns: m.rawPns ?? [],
        position: m.position, condition: m.condition, source: m.source, status: "needs_review" }] };
    });
    return { ...data, version: 2, members };
  }
  if (!data.members.every((m: Member) => m && strings([m.modelId, m.partId]) && Array.isArray(m.evidence)
    && m.evidence.every(e => e && strings(e.rawPns) && strings([e.position, e.condition, e.source])
      && ["confirmed", "needs_review"].includes(e.status)))) throw new Error("机型适用明细无法读取");
  return data;
}

function readInitial() {
  try {
    const raw = localStorage.getItem(key);
    return { catalog: raw ? decode(raw) : seedCatalog(), persistent: true, warning: "" };
  } catch {
    return { catalog: seedCatalog(), persistent: false, warning: "本机存储无法读取。本次可以体验，修改仅保留到关闭页面。" };
  }
}

export function useCatalog() {
  const [initial] = useState(readInitial);
  const [catalog, setCatalog] = useState(initial.catalog);
  const current = useRef(catalog);
  const [persistent, setPersistent] = useState(initial.persistent);
  const [warning, setWarning] = useState(initial.warning);
  function show(next: Catalog) {
    current.current = next;
    setCatalog(next);
  }
  useEffect(() => {
    if (!persistent) return;
    function receive(event: StorageEvent) {
      if (event.key !== key) return;
      try {
        show(event.newValue ? decode(event.newValue) : seedCatalog());
        setWarning("另一标签页已更新本机原型，请按当前清单核对。");
      } catch {
        setPersistent(false);
        setWarning("另一标签页的数据无法读取，本页改用临时保存。");
      }
    }
    window.addEventListener("storage", receive);
    return () => window.removeEventListener("storage", receive);
  }, [persistent]);

  function commit(change: (latest: Catalog) => Catalog) {
    let canStore = persistent;
    let saved: Catalog | undefined;
    if (canStore) {
      try {
        const raw = localStorage.getItem(key);
        saved = raw ? decode(raw) : undefined;
      } catch { canStore = false; }
    }
    if (saved && saved.revision !== current.current.revision) {
      show(saved);
      throw new Error("本机资料刚有变更。请核对最新预览后再次确认。");
    }
    const next = change(current.current);
    if (canStore) {
      try { localStorage.setItem(key, JSON.stringify(next)); }
      catch { canStore = false; }
    }
    if (!canStore) {
      setPersistent(false);
      setWarning("浏览器无法持久保存。修改已应用到本次体验，关闭页面后会失去。");
    }
    show(next);
  }
  return { catalog, commit, persistent, warning, dismissWarning: () => setWarning("") };
}
