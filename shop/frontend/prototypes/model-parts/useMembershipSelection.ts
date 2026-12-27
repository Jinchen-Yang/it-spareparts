import { useEffect, useMemo, useState } from "react";
import { validMembershipVersion } from "./operations";
import type { Member } from "./types";

// 同一个 PN 可能在多个机型之下。机型的次序不改变归属，增删归属或任一归属版本变化都使勾选失效。
export function membershipSnapshots(members: Member[], visibleIds: Set<string>) {
  const byPart = new Map<string, Member[]>();
  for (const member of members) {
    if (!visibleIds.has(member.partId)) continue;
    const rows = byPart.get(member.partId);
    if (rows) rows.push(member); else byPart.set(member.partId, [member]);
  }
  const snapshots = new Map<string, string>();
  for (const [id, rows] of byPart) {
    if (!rows.every(row => validMembershipVersion(row.membershipVersion))) continue;
    const versions = rows.map(row => [row.modelId, row.membershipVersion] as const);
    versions.sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
    snapshots.set(id, JSON.stringify(versions));
  }
  return snapshots;
}

interface Selection { revision: number; entries: Map<string, string>; removed: number }

function reconcile(selection: Selection, revision: number, current: Map<string, string>): Selection {
  if (!selection.entries.size) return selection;
  const entries = new Map<string, string>();
  if (selection.revision === revision) {
    for (const [id, snapshot] of selection.entries) {
      if (current.get(id) === snapshot) entries.set(id, snapshot);
    }
  }
  if (entries.size === selection.entries.size) return selection;
  return { revision, entries, removed: selection.removed + selection.entries.size - entries.size };
}

export function useMembershipSelection(revision: number, current: Map<string, string>) {
  const [selection, setSelection] = useState<Selection>(() => ({ revision, entries: new Map(), removed: 0 }));
  const active = useMemo(() => reconcile(selection, revision, current), [selection, revision, current]);
  // 当次渲染立即屏蔽过期项。持久清除后，即使归属重新出现也必须由用户重新选择。
  useEffect(() => {
    if (active !== selection) setSelection(previous => reconcile(previous, revision, current));
  }, [active, selection, revision, current]);
  const checked = useMemo(() => new Set(active.entries.keys()), [active.entries]);
  function toggle(ids: string[], add: boolean) {
    setSelection(previous => {
      const entries = new Map(reconcile(previous, revision, current).entries);
      for (const id of ids) {
        const snapshot = current.get(id);
        if (add && snapshot !== undefined) entries.set(id, snapshot);
        else entries.delete(id);
      }
      return { revision, entries, removed: 0 };
    });
  }
  function clear() { setSelection({ revision, entries: new Map(), removed: 0 }); }
  const warning = active.removed ? `清单已更新，${active.removed} 个 PN 的勾选已失效，请重新选择。` : "";
  return { checked, toggle, clear, warning };
}
