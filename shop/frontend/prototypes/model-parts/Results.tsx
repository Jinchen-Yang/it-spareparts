import { useState } from "react";
import { ApartmentOutlined, InboxOutlined, RightOutlined } from "@ant-design/icons";
import { Dialog } from "./Editors";
import { validMembershipVersion, type Commit } from "./operations";
import { useSubmission } from "./editorRequests";
import type { Catalog, Machine, Part, Pending, SearchResult } from "./types.ts";

import { PartThumbnail, usePartImages } from "./PartImages";
import type { PoolServices } from "./poolServices";
import type { groupPage } from "./partGroups";

export function shortModel(model: Machine) {
  return model.name.replace(/^H3C\s+UniServer\s+/i, "").replace(/^UniServer\s+/i, "");
}

export function ResultTable({ groups, catalog, modelId, queried, open, checked, selectable, toggle, images, edit }: {
  edit?: (row: SearchResult) => void; checked?: Set<string>; selectable?: Map<string, string>; toggle?: (id: string, add: boolean) => void; images?: PoolServices["images"];
  groups: ReturnType<typeof groupPage>; catalog: Catalog; modelId: string; queried: boolean; open: (part: Part) => void;
}) {
  const media = usePartImages(groups.flatMap(g => g.rows.map(r => r.part.id)), images);
  const models = new Map(catalog.models.map(m => [m.id, m]));
  return <table className="result-table" aria-label="备件查询结果">
    <thead><tr><th>备件 / PN</th><th>部件 / 规格</th><th>适用配置</th>
      <th>{modelId ? "安装位置" : "匹配机型"}</th><th aria-label="查看档案" /></tr></thead>
    {groups.map(group => <tbody key={group.key} aria-label={(group.custom ? "自定义组 " : "自动分类 ") + group.name}>
      <tr className="part-group"><th colSpan={5} scope="rowgroup">
        <div><strong>{group.name}</strong>{group.custom && <span>自定义组</span>}
          <small>{group.total} 个 PN{group.continued && " · 续"}</small>
        </div>
      </th></tr>
      {group.rows.map(row => {
      const { part, members, reasons } = row;
      const modelNames = members.map(m => models.get(m.modelId)).filter((m): m is Machine => Boolean(m)).map(shortModel);
      const positions = [...new Set(members.flatMap(m => m.evidence.filter(e => e.status === "confirmed").map(e => e.position)).filter(Boolean))];
      return <tr key={part.id}>
        <td className="identity-cell"><div className="pn-identity">
          {checked && <input type="checkbox" aria-label={"选择 " + part.pn} checked={checked.has(part.id)} disabled={!selectable?.has(part.id)} onChange={e => toggle?.(part.id, e.target.checked)} />}
          {images && <PartThumbnail pn={part.pn} image={media.reply?.images.get(part.id)} loaded={Boolean(media.reply)} failed={media.reply?.failed} retry={media.retry} />}
          <button className="part-link" onClick={() => open(part)}>
          <strong>{part.name}</strong><code>{part.pn}</code></button></div>
          {queried && reasons.length > 0 && <div className="reason">命中 {reasons.join(" · ")}</div>}</td>
        <td className="spec-cell"><span className="type-label">{part.category}</span>
          {part.specs.length > 0 && <span className="spec-line">{part.specs.join(" · ")}</span>}</td>
        <td className="scope-cell"><span className="mobile-label">适用配置 </span>{[...new Set(members.flatMap(m => m.evidence.filter(e => e.status === "confirmed").map(e => e.condition)).filter(Boolean))].join("、") || "未注明"}</td>
        <td className="scope-cell"><span className="mobile-label">{modelId ? "位置 " : "机型 "}</span>
          {modelId ? positions.join("、") || "待补位置" : modelNames.join("、")}</td>
        <td className="open-cell">{edit && <button className="bare small" aria-label={"编辑 " + part.pn + " 归属"} onClick={() => edit(row)}>编辑</button>}<button className="icon-button" aria-label={"查看 " + part.pn + " 详情"} onClick={() => open(part)}><RightOutlined aria-hidden="true" /></button></td>
      </tr>;
    })}</tbody>)}
  </table>;
}

export function EmptyResults({ title, children }: { title: string; children?: React.ReactNode }) {
  return <div className="empty-results"><InboxOutlined aria-hidden="true" /><strong>{title}</strong>{children}</div>;
}

export function PendingList({ rows, catalog, onReview }: { rows: Pending[]; catalog: Catalog; onReview?: (row: Pending) => void }) {
  return <div className="pending-list">{rows.map(row =>
    <div className="pending-item" key={row.id}>
      <div><code>{row.rawPn}</code><div className="list-secondary">
        {catalog.models.find(m => m.id === row.modelId)?.name} · {row.position || "位置待补"}</div>
        {row.source && <div className="list-secondary">来源 {row.source}</div>}</div>
      <span className="pending-status">{row.candidateIds.length ? row.candidateIds.length + " 个匹配档案" : "未匹配到档案"}</span>
      {onReview && <button className="btn" onClick={() => onReview(row)}>核对归属</button>}
    </div>
  )}</div>;
}

export function PartDetail({ part, catalog, result, onClose, onModel, commit, requireMembershipVersion, onMessage }: {
  part: Part; catalog: Catalog; result?: SearchResult; onClose: () => void; onModel: (id: string) => void;
  commit?: Commit; requireMembershipVersion: boolean; onMessage: (msg: string) => void;
}) {
  const [removing, setRemoving] = useState<{ model: string; revision: number; membershipVersion?: string } | null>(null);
  const saving = useSubmission();
  const members = catalog.members.filter(m => m.partId === part.id);
  return <Dialog title="备件档案" onClose={() => { if (!saving.busy) onClose(); }} wide>
    <div className="detail-body">
      <div className="detail-heading"><span className="type-label">{part.category}</span><h3>{part.name}</h3><code>{part.pn}</code></div>
      <p className="list-secondary">关联机型 {members.length} 款</p>
      <dl className="detail-specs"><dt>规格</dt><dd>{part.specs.join(" · ") || "待补充"}</dd>
        <dt>档案别名</dt><dd>{part.aliases.join("、") || "暂无"}</dd>
        {Boolean(result?.reasons.length) && <><dt>查询命中</dt><dd>{result?.reasons.join(" · ")}</dd></>}</dl>
      <h4 className="detail-section"><ApartmentOutlined aria-hidden="true" /> 所属机型</h4>
      {members.map(member => {
        const model = catalog.models.find(m => m.id === member.modelId);
        if (!model) return null;
        const missingVersion = requireMembershipVersion && !validMembershipVersion(member.membershipVersion);
        const changed = removing !== null && (removing.revision !== catalog.revision || removing.membershipVersion !== member.membershipVersion);
        return <section className="relation-card" key={model.id}>
          <div className="relation-head"><button className="text-button" onClick={() => onModel(model.id)}>{model.name} <RightOutlined aria-hidden="true" /></button>
            {commit && <button className="bare small" disabled={saving.busy || missingVersion} onClick={() => {
              setRemoving({ model: model.id, revision: catalog.revision, membershipVersion: member.membershipVersion }); saving.setError("");
            }}>移出此机型</button>}</div>
          {commit && missingVersion && <p className="list-secondary">缺少归属版本，请刷新清单后再移出。</p>}
          {catalog.version === 3 && <dl className="relation-fields">
            <dt>{member.groupName ? "自定义组" : "自动分类"}</dt><dd>{member.groupName || part.majorCategory || part.category || "未分类"}</dd>
            <dt>标准用量</dt><dd>{member.quantity ?? "未填写"}</dd><dt>备注</dt><dd>{member.note || "未填写"}</dd></dl>}
          {member.evidence.map((detail, index) => <div className="relation-evidence" key={index}>
            {detail.status === "needs_review" && <strong className="pending-status">历史资料待核</strong>}
            <dl className="relation-fields"><dt>部位</dt><dd>{detail.position || "待补充"}</dd>
              <dt>适用配置</dt><dd>{detail.condition || "待补充"}</dd>
              {detail.rawPns.length > 0 && <><dt>录入原号</dt><dd>{detail.rawPns.join("、")}</dd></>}
              <dt>归属依据</dt><dd>{detail.source || "待补充来源"}</dd></dl>
          </div>)}
          {commit && removing?.model === model.id && <div className="remove-check"><span>确认移出 {shortModel(model)}？</span>
            <button className="btn" disabled={saving.busy} onClick={() => setRemoving(null)}>取消</button>
            <button className="btn danger" disabled={saving.busy || missingVersion || changed} onClick={() => {
              void saving.submit(() => commit({ action: "remove", modelId: model.id, partId: part.id, expectedMembershipVersion: removing.membershipVersion }, removing.revision), () => {
                onMessage("已从 " + shortModel(model) + " 移出 " + part.pn);
                setRemoving(null);
              });
            }}>{saving.busy ? "正在保存…" : "确认移出"}</button>
            {changed && <span>归属已更新，请重新选择要移出的归属。</span>}</div>}
        </section>;
      })}
      {members.length === 0 && <p className="list-secondary">此 PN 目前没有已确认的机型归属。</p>}
      {saving.error && <p role="alert" className="error-text">{saving.error}</p>}
    </div>
  </Dialog>;
}
