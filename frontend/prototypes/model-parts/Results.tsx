import { useState } from "react";
import { ApartmentOutlined, InboxOutlined, RightOutlined } from "@ant-design/icons";
import { Dialog } from "./Editors";
import { removeMember } from "./domain.ts";
import type { Catalog, Machine, Part, Pending, SearchResult } from "./types.ts";

export function shortModel(model: Machine) {
  return model.name.replace(/^H3C\s+UniServer\s+/i, "").replace(/^UniServer\s+/i, "");
}

function number(value: number | null) {
  return value === null ? "未知" : String(value);
}

export function ResultTable({ rows, catalog, modelId, queried, open }: {
  rows: SearchResult[]; catalog: Catalog; modelId: string; queried: boolean; open: (part: Part) => void;
}) {
  const models = new Map(catalog.models.map(m => [m.id, m]));
  return <table className="result-table" aria-label="备件查询结果">
    <thead><tr><th>备件 / PN</th><th>部件 / 规格</th><th className="num">好件</th><th className="num">坏件</th>
      <th>{modelId ? "安装位置" : "匹配机型"}</th><th aria-label="查看档案" /></tr></thead>
    <tbody>{rows.map(({ part, members, reasons }) => {
      const modelNames = members.map(m => models.get(m.modelId)).filter((m): m is Machine => Boolean(m)).map(shortModel);
      return <tr key={part.id}>
        <td className="identity-cell"><button className="part-link" onClick={() => open(part)}>
          <strong>{part.name}</strong><code>{part.pn}</code></button>
          {queried && reasons.length > 0 && <div className="reason">命中 {reasons.join(" · ")}</div>}</td>
        <td className="spec-cell"><span className="type-label">{part.category}</span>
          {part.specs.length > 0 && <span className="spec-line">{part.specs.join(" · ")}</span>}</td>
        <td className="num"><span className="mobile-label">好件 </span><span className={part.good ? "qty good" : "qty"}>{number(part.good)}</span></td>
        <td className="num"><span className="mobile-label">坏件 </span><span className={part.bad ? "qty bad" : "qty"}>{number(part.bad)}</span></td>
        <td className="scope-cell"><span className="mobile-label">{modelId ? "位置 " : "机型 "}</span>
          {modelId ? members[0]?.position || "待补位置" : modelNames.join("、")}</td>
        <td className="open-cell"><button className="icon-button" aria-label={"查看 " + part.pn + " 详情"} onClick={() => open(part)}><RightOutlined aria-hidden="true" /></button></td>
      </tr>;
    })}</tbody>
  </table>;
}

export function EmptyResults({ title, children }: { title: string; children?: React.ReactNode }) {
  return <div className="empty-results"><InboxOutlined aria-hidden="true" /><strong>{title}</strong>{children}</div>;
}

export function PendingList({ rows, catalog, onReview }: { rows: Pending[]; catalog: Catalog; onReview: (row: Pending) => void }) {
  return <div className="pending-list">{rows.map(row =>
    <div className="pending-item" key={row.id}>
      <div><code>{row.rawPn}</code><div className="list-secondary">
        {catalog.models.find(m => m.id === row.modelId)?.name} · {row.position || "位置待补"}</div>
        {row.source && <div className="list-secondary">来源 {row.source}</div>}</div>
      <span className="pending-status">{row.reason === "ambiguous" ? "匹配到多个 PN" : "未匹配到档案"}</span>
      <button className="btn" onClick={() => onReview(row)}>核对归属</button>
    </div>
  )}</div>;
}

export function PartDetail({ part, catalog, result, onClose, onModel, onCommit, onMessage }: {
  part: Part; catalog: Catalog; result?: SearchResult; onClose: () => void; onModel: (id: string) => void;
  onCommit: (op: (latest: Catalog) => Catalog) => void; onMessage: (msg: string) => void;
}) {
  const [removing, setRemoving] = useState("");
  const [error, setError] = useState("");
  const members = catalog.members.filter(m => m.partId === part.id);
  return <Dialog title="备件档案" onClose={onClose} wide>
    <div className="detail-body">
      <div className="detail-heading"><span className="type-label">{part.category}</span><h3>{part.name}</h3><code>{part.pn}</code></div>
      <div className="detail-stock"><div><span>好件在手</span><strong>{number(part.good)}</strong></div>
        <div><span>坏件在手</span><strong>{number(part.bad)}</strong></div><div><span>已确认机型</span><strong>{members.length}</strong></div></div>
      <dl className="detail-specs"><dt>规格</dt><dd>{part.specs.join(" · ") || "待补充"}</dd>
        <dt>档案别名</dt><dd>{part.aliases.join("、") || "暂无"}</dd>
        {Boolean(result?.reasons.length) && <><dt>查询命中</dt><dd>{result?.reasons.join(" · ")}</dd></>}</dl>
      <h4 className="detail-section"><ApartmentOutlined aria-hidden="true" /> 所属机型</h4>
      {members.map(member => {
        const model = catalog.models.find(m => m.id === member.modelId);
        if (!model) return null;
        return <section className="relation-card" key={model.id}>
          <div className="relation-head"><button className="text-button" onClick={() => onModel(model.id)}>{model.name} <RightOutlined aria-hidden="true" /></button>
            <button className="bare small" onClick={() => { setRemoving(model.id); setError(""); }}>移出此机型</button></div>
          <dl className="relation-fields"><dt>部位</dt><dd>{member.position || "待补充"}</dd>
            <dt>适用配置</dt><dd>{member.condition || "待补充"}</dd>
            {Boolean(member.rawPns?.length) && <><dt>录入原号</dt><dd>{member.rawPns?.join("、")}</dd></>}
            <dt>归属依据</dt><dd>{member.source || "待补充来源"}</dd></dl>
          {removing === model.id && <div className="remove-check"><span>确认移出 {shortModel(model)}？</span>
            <button className="btn" onClick={() => setRemoving("")}>取消</button>
            <button className="btn danger" onClick={() => {
              try {
                onCommit(state => removeMember(state, model.id, part.id));
                onMessage("已从 " + shortModel(model) + " 移出 " + part.pn);
                setRemoving("");
              } catch (e) { setError(e instanceof Error ? e.message : "请重新核对当前归属。"); }
            }}>确认移出</button></div>}
        </section>;
      })}
      {members.length === 0 && <p className="list-secondary">此 PN 目前没有已确认的机型归属。</p>}
      {error && <p role="alert" className="error-text">{error}</p>}
    </div>
  </Dialog>;
}
