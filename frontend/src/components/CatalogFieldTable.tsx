import type { Pn } from "../api";
import type { CatalogAudit } from "../api/catalogTasks";
import { displayValue, parameterLabel, parameterValue } from "./productValues";

const fieldNames: Record<string, string> = {
  brand: "品牌", manufacturer: "制造商", category_major: "品类大类", category_minor: "品类小类",
  summary: "商品简介", specs: "参数", assignee_id: "负责人编号",
  good_title: "好件标题", good_description: "好件描述", bad_title: "坏件标题", bad_description: "坏件描述",
};
const label = (field: string) => field.startsWith("specs.") ? `参数 · ${parameterLabel(field.slice(6))}` : fieldNames[field] || field;
const value = (field: string, content: unknown) => content === null || content === undefined || content === "" ? "未填写"
  : field.startsWith("specs.") ? parameterValue(field.slice(6), content) : displayValue(content);

export function CatalogAuditTable({ items }: { items: CatalogAudit[] }) {
  return <div className="merge-table-scroll" tabIndex={0} role="region" aria-label="人工修改记录表格">
    <table className="merge-table"><caption>最近人工修改记录</caption>
      <thead><tr>{["字段", "修改前", "修改后", "操作人", "版本", "时间（北京时间）"].map((title) => <th scope="col" key={title}>{title}</th>)}</tr></thead>
      <tbody>{items.map((item) => <tr key={item.id}><th scope="row">{label(item.field)}</th><td>{value(item.field, item.before)}</td><td>{value(item.field, item.after)}</td><td>{item.actor.display_name}</td><td>{item.catalog_revision}</td><td>{new Date(item.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })}</td></tr>)}</tbody>
    </table>
  </div>;
}

export function CatalogSnapshotTable({ pn }: { pn: Pn }) {
  const fields: [string, unknown][] = [
    ...(["brand", "manufacturer", "category_major", "category_minor", "summary"] as const).map((key): [string, unknown] => [key, pn[key]]),
    ...Object.entries(pn.specs).map(([key, content]): [string, unknown] => [`specs.${key}`, content]),
    ...pn.skus.flatMap((sku): [string, unknown][] => [[`${sku.grade}_title`, sku.title], [`${sku.grade}_description`, sku.description]]),
  ];
  return <div className="merge-table-scroll" tabIndex={0} role="region" aria-label="最新资料表格">
    <table className="merge-table catalog-snapshot-table"><caption>最新资料（版本 {pn.catalog_revision ?? 0}）</caption>
      <thead><tr><th scope="col">字段</th><th scope="col">最新值</th></tr></thead>
      <tbody>{fields.map(([field, content]) => <tr key={field}><th scope="row">{label(field)}</th><td>{value(field, content)}</td></tr>)}</tbody>
    </table>
  </div>;
}
