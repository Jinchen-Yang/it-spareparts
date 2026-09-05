/**
 * API 层 = 前端对后端的全部要求。
 *
 * 每个函数用 endpoint() 登记一条契约（方法、路径、用途、所在页面、请求 / 响应形状），
 * `npm run api-contract` 会把 CONTRACT 汇总成 docs/api-contract.md。
 * 原型期实现直接操作 src/mock/store；后端就绪后把 impl 换成 fetch，契约不变。
 */
import { audit, currentUser, notify, now, store } from "../mock/store.ts";
import { CATALOG, nextId } from "../mock/data.ts";
import {
  completenessOf,
  type BusinessSettings,
  type Claim,
  type CopyVersion,
  type Deal,
  type Dossier,
  type DossierStatus,
  type FileKind,
  type ImportBatch,
  type InboxItem,
  type InspectionRecord,
  type KitVersion,
  type ProvenanceKind,
  type TerminalReason,
  type User,
  type AuditLog,
  type DocType,
  type Repairability,
  type PriceRefSnapshot,
  repairabilityFromLocation,
} from "../domain/types.ts";

export interface EndpointSpec {
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  path: string;
  summary: string;
  pages: string[];
  request?: string;
  response?: string;
  notes?: string;
}
export const CONTRACT: EndpointSpec[] = [];

const LATENCY_MS = 120;
function endpoint<A extends unknown[], R>(spec: EndpointSpec, impl: (...args: A) => R): (...args: A) => Promise<R> {
  CONTRACT.push(spec);
  return (...args: A) =>
    new Promise<R>((resolve, reject) => {
      setTimeout(() => {
        try {
          resolve(impl(...args));
        } catch (e) {
          reject(e);
        }
      }, LATENCY_MS);
    });
}

export class ApiError extends Error {}

function findDossier(id: string): Dossier {
  const d = store.dossiers.find((x) => x.dossierId === id);
  if (!d) throw new ApiError("档案不存在");
  return d;
}
function pushTimeline(d: Dossier, kind: string, text: string): void {
  d.timeline.push({ at: now(), actor: currentUser().name, kind, text });
  d.updatedAt = now();
  audit(kind, d.dossierNo, text);
}
function activeClaims(d: Dossier): Claim[] {
  return d.claims.filter((c) => c.status === "active");
}
/** 状态机：补全项齐 → ready；失效 → enrich（保留领单则回 claimed）；只在 enrich/ready/claimed 之间自动流转。 */
function recomputeStatus(d: Dossier, reason?: string): void {
  if (!["enrich", "ready", "claimed"].includes(d.status)) return;
  const c = completenessOf(d);
  const items = store.settings.completenessItems;
  const complete = items.every((k) => c[k]);
  const currentKit = d.kits.find((k) => k.status === "ready" || k.status === "draft");
  const reviewOk = !store.settings.kitReviewRequired || (currentKit && Object.values(currentKit.checklist).every(Boolean));
  const hasClaims = activeClaims(d).length > 0;
  if (complete && reviewOk) {
    if (currentKit && currentKit.status === "draft") {
      currentKit.status = "ready";
      currentKit.readyAt = now();
    }
    const next: DossierStatus = hasClaims ? "claimed" : "ready";
    if (d.status !== next) {
      d.status = next;
      pushTimeline(d, "ready", next === "ready" ? "补全项齐，准备包就绪，档案进入可领" : "重新就绪，仍有有效领单，回到已领");
    }
  } else if (d.status !== "enrich") {
    const readyKit = d.kits.find((k) => k.status === "ready");
    if (readyKit) {
      readyKit.status = "expired";
      readyKit.expiredReason = reason ?? "补全项失效";
    }
    d.status = "enrich";
    pushTimeline(d, "kit_expired", `${reason ?? "补全项失效"}，准备包过期，档案退回待补全${hasClaims ? "（保留领单，标待重审）" : ""}`);
  }
}

// ---------- 账号 ----------
export const listUsers = endpoint<[], User[]>(
  { method: "GET", path: "/api/accounts", summary: "账号列表", pages: ["账号中心"], response: "User[]" },
  () => store.users,
);
export const me = endpoint<[], User>(
  { method: "GET", path: "/api/auth/me", summary: "当前登录用户与权限键", pages: ["全局"], response: "User" },
  () => currentUser(),
);
export const login = endpoint<[string], User>(
  { method: "POST", path: "/api/auth/login", summary: "登录（原型：切换当前用户）", pages: ["登录"], request: "{ username, password }", response: "{ token, user: User }" },
  (userId) => {
    store.currentUserId = userId;
    notify();
    return currentUser();
  },
);
export const updateUser = endpoint<[string, Partial<User>], User>(
  { method: "PATCH", path: "/api/accounts/{userId}", summary: "改角色 / 数据权限键 / 停用", pages: ["账号中心"], request: "Partial<User>", response: "User" },
  (id, patch) => {
    const u = store.users.find((x) => x.userId === id)!;
    Object.assign(u, patch);
    audit("account_update", u.name, JSON.stringify(patch));
    notify();
    return u;
  },
);

// ---------- 导入 ----------
export const listBatches = endpoint<[], ImportBatch[]>(
  { method: "GET", path: "/api/imports/batches", summary: "导入批次列表", pages: ["导入中心"], response: "ImportBatch[]（不含 candidateRows）" },
  () => store.batches,
);
export const getBatch = endpoint<[string], ImportBatch>(
  { method: "GET", path: "/api/imports/batches/{batchId}", summary: "批次详情：预检报告 + 候选行", pages: ["导入中心"], response: "ImportBatch" },
  (id) => {
    const b = store.batches.find((x) => x.batchId === id);
    if (!b) throw new ApiError("批次不存在");
    return b;
  },
);
export const previewUpload = endpoint<[{ fileName: string; docType: DocType; sizeKb: number }], ImportBatch>(
  {
    method: "POST",
    path: "/api/imports/preview",
    summary: "上传 Excel，零写入预检：双表头解析、三路信号候选识别、脱敏列 / 空列、差异",
    pages: ["导入中心"],
    request: "multipart: file, docType, Idempotency-Key",
    response: "ImportBatch(status=pending, report, candidateRows)",
    notes:
      "同 SHA256 已 applied → 直接返回旧批次。子表列的字段码前缀是随机串（入库单 stacyxku…、发货单 sapeljdnhhuqwh…、销售订单 shwcgtgptew90…、返库单 syiijz52vseawt…），不可依赖，必须按中文名前缀「备件明细. / 订单明细.」匹配；列数不能作模板身份判据（真实入库单 155 列、发货单 165、销售订单 171、返库单 121，由用户逐次勾选）。docType=sales_order_pricebook 只抽价格库，不产生候选行。",
  },
  ({ fileName, docType, sizeKb }) => {
    // 原型：按 docType 复用一份同类型的预检结果作为模板
    const template =
      store.batches.find((b) => b.docType === docType) ??
      store.batches.find((b) => b.status === "pending") ??
      store.batches[0];
    const batch: ImportBatch = {
      ...template,
      batchId: nextId("b"),
      docType,
      fileName,
      fileHash: Array.from({ length: 64 }, () => "0123456789abcdef"[Math.floor(Math.random() * 16)]).join(""),
      sizeKb,
      uploadedBy: currentUser().name,
      createdAt: now(),
      appliedAt: undefined,
      status: "pending",
      candidateRows: template.candidateRows.map((r) => ({ ...r, signals: [...r.signals] })),
      createdDossierIds: [],
    };
    store.batches.unshift(batch);
    audit("import_preview", batch.batchId, `上传 ${fileName}，预检完成`);
    notify();
    return batch;
  },
);
export const applyBatch = endpoint<[string, string[]], { created: Dossier[]; skipped: { key: string; reason: string }[] }>(
  {
    method: "POST",
    path: "/api/imports/batches/{batchId}/apply",
    summary: "应用批次：勾选行建档并进入变卖（一行一件，不拆分）",
    pages: ["导入中心"],
    request: "{ selectedRowKeys: string[], selectAllMatching?: {signal?, warehouse?, month?}, Idempotency-Key }",
    response: "{ createdDossierIds: string[], skipped: {key, reason}[] }",
    notes:
      "整批事务：任一行失败零写入。幂等键 = (入库单号, 明细 ObjectId)，不用 SN —— 实测 SN 非空 52,112 但唯一只有 51,260，约 850 个 SN 重复出现（同件多次进出）。数量恒为 1（52,117/52,119），qty≠1 的行进异常清单不自动建档。",
  },
  (batchId, keys) => {
    const b = store.batches.find((x) => x.batchId === batchId);
    if (!b) throw new ApiError("批次不存在");
    if (b.status === "applied") throw new ApiError("批次已应用");
    const created: Dossier[] = [];
    const skipped: { key: string; reason: string }[] = [];
    b.candidateRows.forEach((r) => {
      r.selected = keys.includes(r.key);
      if (!r.selected || !r.provenanceKind) return;
      if (r.qty !== 1) {
        // 实测 52,119 行数量恒为 1；qty≠1 只可能是导出异常，交人工，不自动拆
        skipped.push({ key: r.key, reason: `数量为 ${r.qty}，不是一行一件，需人工确认` });
        return;
      }
      const part = CATALOG.find((p) => p.pnStd.toLowerCase() === r.pn.toLowerCase());
      {
        const seq = store.dossiers.length + 1;
        const internalNo = `U-202609-${String(seq).padStart(4, "0")}`;
        const hasSn = !!r.sn;
        const d: Dossier = {
          dossierId: nextId("d"),
          dossierNo: `EC-${now().slice(0, 10).replace(/-/g, "")}-${String(seq).padStart(4, "0")}`,
          identityKind: hasSn ? "sn" : "internal",
          identityKey: hasSn ? r.sn.toUpperCase() : internalNo,
          snRaw: hasSn ? r.sn : undefined,
          // 自贴码不再是独立身份级别，只作可扫码别名保留（SN == 自贴码 52,111/52,119）
          selfCode: r.selfCode || undefined,
          internalNo,
          generation: 1,
          pnRaw: r.pn,
          pnStd: part?.pnStd ?? r.pn,
          part: part ? { partId: part.partId, pnStd: part.pnStd, description: part.description, brand: part.brand, categoryMajor: part.categoryMajor, categoryMinor: part.categoryMinor, specs: part.specs, resolveReason: part.resolveReason, asOf: now().slice(0, 10) } : undefined,
          provenanceKind: r.provenanceKind,
          sourceRef: { docType: b.docType, headNo: r.headNo, lineSeq: r.lineSeq, batchId: b.batchId },
          projectNameSnapshot: null,
          h3TestResult: r.testResult,
          h3FaultDesc: r.faultDesc,
          h3Warehouse: r.warehouse,
          h3Location: r.locationRaw,
          h3InboundDate: r.inboundDate,
          status: "enrich",
          attachments: [],
          copies: [],
          kits: [],
          claims: [],
          timeline: [],
          createdAt: now(),
          updatedAt: now(),
        };
        d.timeline.push({ at: now(), actor: currentUser().name, kind: "created", text: `导入批次 ${b.batchId} 应用，建档（来源 ${r.headNo} 第 ${r.lineSeq} 行 · ${r.candidateReason}）` });
        store.dossiers.unshift(d);
        created.push(d);
      }
    });
    b.status = "applied";
    b.appliedAt = now();
    b.createdDossierIds = created.map((d) => d.dossierId);
    audit("import_apply", b.batchId, `应用批次，建档 ${created.length} 条${skipped.length ? `，跳过异常行 ${skipped.length} 条` : ""}`);
    notify();
    return { created, skipped };
  },
);

// ---------- 档案 ----------
export interface DossierFilter {
  status?: DossierStatus[];
  q?: string;
  provenance?: ProvenanceKind[];
  category?: string;
  /** 处置信号：按库位派生的可维修性筛选 */
  repairability?: Repairability[];
  /** 只看价格库未命中的件（真实占比 50.4%，1,560/3,096） */
  noPriceRefOnly?: boolean;
  weakOnly?: boolean;
  claimant?: string;
}
export const listDossiers = endpoint<[DossierFilter?], Dossier[]>(
  {
    method: "GET",
    path: "/api/dossiers",
    summary: "档案列表（按状态 / 来源 / 品类 / 可维修性 / 有无参考价 / 领单人筛选，模糊搜 SN / PN / 自贴码 / 档案号）",
    pages: ["档案列表", "可领清单", "我领的", "上传与收件箱", "打扮工作台"],
    request: "query: status[], q, provenance[], category, repairability[], noPriceRefOnly, weakOnly, claimant, page, pageSize, sort",
    response: "{ items: Dossier[], total, facets: { byStatus, byRepairability, noPriceRef } }",
    notes: "存量约 2,800 件、每月新增约 500 件 → 服务端 keyset 分页（页长 50，P95 < 500ms），facets 由后端一次算好，前端不做第二次全量请求",
  },
  (f = {}) =>
    store.dossiers.filter((d) => {
      if (f.status?.length && !f.status.includes(d.status)) return false;
      if (f.provenance?.length && !f.provenance.includes(d.provenanceKind)) return false;
      if (f.category && d.part?.categoryMajor !== f.category) return false;
      if (f.repairability?.length && !f.repairability.includes(repairabilityFromLocation(d.h3Location))) return false;
      if (f.noPriceRefOnly && d.priceRef?.matched !== false) return false;
      if (f.weakOnly && d.identityKind !== "internal") return false;
      if (f.claimant && !d.claims.some((c) => c.claimantUserId === f.claimant && c.status === "active")) return false;
      if (f.q) {
        const q = f.q.toLowerCase();
        const hay = [d.dossierNo, d.identityKey, d.snRaw, d.selfCode, d.internalNo, d.pnStd, d.pnRaw, d.part?.description, d.part?.brand].filter(Boolean).join(" ").toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    }),
);
export const getDossier = endpoint<[string], Dossier>(
  { method: "GET", path: "/api/dossiers/{dossierId}", summary: "档案详情：时间线、附件、检测、型号、参考价、文案 / 准备包版本、领单、成交", pages: ["档案详情"], response: "Dossier（项目 / 客户字段按 data_customer 脱敏）" },
  (id) => findDossier(id),
);
export const upgradeIdentity = endpoint<[string, { sn?: string; selfCode?: string }], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/identity", summary: "补录 SN（身份单向升级，旧键留作别名）", pages: ["档案详情", "上传与收件箱"], request: "{ sn?, selfCode?, evidenceFileId? }", response: "Dossier", notes: "身份键 v0.5 两级，只允许 internal→sn；自贴码只作可扫码别名，与 SN 不一致时置 identity_conflict 交人工（实测 SN == 自贴码 52,111/52,119 = 99.98%）。身份键**不唯一**：约 850 个 SN 在入库单里重复出现（同件多次进出），同 SN 允许多条活动档案，只在详情页提示「同 SN 另有 N 条档案」" },
  (id, { sn, selfCode }) => {
    const d = findDossier(id);
    const key = (sn ?? selfCode ?? "").trim().toUpperCase();
    if (!key) throw new ApiError("请填写 SN 或自贴码");
    const dup = store.dossiers.find((x) => x.dossierId !== id && x.identityKey === key && ["enrich", "ready", "claimed"].includes(x.status));
    if (dup) throw new ApiError(`身份键 ${key} 已被活动档案 ${dup.dossierNo} 占用`);
    const old = `${d.identityKind}:${d.identityKey}`;
    if (sn) {
      d.snRaw = sn;
      d.identityKind = "sn";
      d.identityKey = key;
    } else if (selfCode) {
      // 自贴码不是身份级别：只登记为别名，不改 identityKind / identityKey
      d.selfCode = selfCode;
      if (d.snRaw && d.snRaw.trim().toUpperCase() !== key) {
        pushTimeline(d, "identity_conflict", `自贴码 ${key} 与 SN ${d.snRaw} 不一致，置 identity_conflict 交人工`);
      }
      notify();
      return d;
    }
    pushTimeline(d, "identity_upgrade", `身份升级 ${old} → ${d.identityKind}:${key}`);
    notify();
    return d;
  },
);
export const reclassify = endpoint<[string, ProvenanceKind, string], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/provenance", summary: "人工改判来源类型", pages: ["档案详情"], request: "{ provenanceKind, reason }", response: "Dossier" },
  (id, kind, reason) => {
    const d = findDossier(id);
    pushTimeline(d, "reclassify", `来源类型 ${d.provenanceKind} → ${kind}：${reason}`);
    d.provenanceKind = kind;
    notify();
    return d;
  },
);
export const terminateDossier = endpoint<[string, TerminalReason, string], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/terminate", summary: "终止档案（退回来源 / 遗失 / 并入，v0.5 三值），领单一并关闭", pages: ["档案详情"], request: "{ terminalReason, note, mergedIntoId? }", response: "Dossier", notes: "管理员；可撤销回待补全（merged 除外）。v0.5 删除 split「已拆分」：入库数量恒为 1（52,117/52,119），拆分路径命中 0 行" },
  (id, reason, note) => {
    const d = findDossier(id);
    if (!["enrich", "ready", "claimed"].includes(d.status)) throw new ApiError("当前状态不可终止");
    activeClaims(d).forEach((c) => {
      c.status = "closed_by_admin";
      c.closedAt = now();
      c.closeReason = "档案终止";
    });
    d.status = "closed";
    d.terminalReason = reason;
    pushTimeline(d, "closed", `终止（${reason}）：${note}`);
    notify();
    return d;
  },
);
export const reopenDossier = endpoint<[string, string], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/reopen", summary: "撤销终止，回到待补全", pages: ["档案详情"], request: "{ reason }", response: "Dossier" },
  (id, reason) => {
    const d = findDossier(id);
    if (d.status !== "closed" || d.terminalReason === "merged") throw new ApiError("不可撤销");
    d.status = "enrich";
    d.terminalReason = undefined;
    pushTimeline(d, "reopen", `撤销终止：${reason}`);
    recomputeStatus(d);
    notify();
    return d;
  },
);
export const voidDossier = endpoint<[string, string], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/void", summary: "作废错建档案（仅待补全且无领单）", pages: ["档案详情"], request: "{ reason }", response: "Dossier" },
  (id, reason) => {
    const d = findDossier(id);
    if (d.status !== "enrich" || activeClaims(d).length) throw new ApiError("只有待补全且无领单的档案可作废");
    d.status = "void";
    pushTimeline(d, "void", `作废：${reason}`);
    notify();
    return d;
  },
);

// ---------- 检测与附件 ----------
export const saveInspection = endpoint<[string, Omit<InspectionRecord, "recordedBy" | "recordedAt">], Dossier>(
  { method: "PUT", path: "/api/dossiers/{dossierId}/inspection", summary: "保存检测记录（结论 / 成色 / 缺陷 / 报告文件）", pages: ["档案详情", "上传与收件箱"], request: "InspectionRecord", response: "Dossier", notes: "修改已就绪档案的检测结论 → 准备包过期、退回待补全" },
  (id, rec) => {
    const d = findDossier(id);
    const changed = !!d.inspection && (d.inspection.conclusion !== rec.conclusion || d.inspection.conditionGrade !== rec.conditionGrade);
    d.inspection = { ...rec, recordedBy: currentUser().name, recordedAt: now() };
    pushTimeline(d, "inspection", `${changed ? "修改" : "上传"}检测记录，成色 ${rec.conditionGrade}`);
    if (changed && d.status !== "enrich") {
      const kit = d.kits.find((k) => k.status === "ready");
      if (kit) {
        kit.status = "expired";
        kit.expiredReason = "检测结论已修改";
      }
      const hasClaims = activeClaims(d).length > 0;
      d.status = "enrich";
      pushTimeline(d, "kit_expired", `检测结论修改，准备包过期，档案退回待补全${hasClaims ? "（保留领单，标待重审）" : ""}`);
    } else recomputeStatus(d);
    notify();
    return d;
  },
);
export const uploadAttachment = endpoint<[string, FileKind, string], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/attachments", summary: "单件上传图片 / 视频 / PDF 并指定用途", pages: ["档案详情", "上传与收件箱"], request: "multipart: file, kind", response: "Dossier", notes: "同 sha256 复用 file_id 只新建关联" },
  (id, kind, fileName) => {
    const d = findDossier(id);
    d.attachments.push({ fileId: nextId("f"), kind, fileName, swatch: "#5B7DB1", sizeKb: 800, uploadedBy: currentUser().name, uploadedAt: now() });
    pushTimeline(d, "attachment", `上传 ${fileName}（${kind}）`);
    recomputeStatus(d);
    notify();
    return d;
  },
);
export const removeAttachment = endpoint<[string, string], Dossier>(
  { method: "DELETE", path: "/api/dossiers/{dossierId}/attachments/{fileId}", summary: "移除附件关联（文件保留）", pages: ["档案详情"], response: "Dossier", notes: "删主图 → 补全项失效自动退回" },
  (id, fileId) => {
    const d = findDossier(id);
    const a = d.attachments.find((x) => x.fileId === fileId);
    d.attachments = d.attachments.filter((x) => x.fileId !== fileId);
    pushTimeline(d, "attachment_removed", `移除 ${a?.fileName ?? fileId}`);
    recomputeStatus(d, a?.kind === "photo_main" ? "主图已移除" : undefined);
    notify();
    return d;
  },
);
export const uploadZip = endpoint<[string, number], { matched: number; pending: number; duplicate: number }>(
  { method: "POST", path: "/api/attachments/zip", summary: "zip 批量上传，按文件名 {SN}__序号 / 子目录 SN 自动匹配", pages: ["上传与收件箱"], request: "multipart: zip", response: "{ matched, pending, duplicate, items: InboxItem[] }", notes: "zip 按 sha256 幂等；未命中进收件箱不丢弃" },
  (zipName, count) => {
    let matched = 0;
    let pending = 0;
    const cands = store.dossiers.filter((d) => ["enrich", "ready", "claimed"].includes(d.status));
    for (let i = 0; i < count; i += 1) {
      const d = cands[(i * 7) % cands.length];
      if (i % 4 === 3) {
        pending += 1;
        store.inbox.unshift({ inboxId: nextId("ib"), fileName: `IMG_${5000 + i}.jpg`, zipName, parsedSn: null, parsedSeq: null, parsedKind: "photo_detail", matchMethod: null, confidence: 0, status: "pending", reason: "文件名不含 SN / 自贴码" });
      } else {
        matched += 1;
        const seq = (i % 3) + 1;
        const kind: FileKind = seq === 1 && !d.attachments.some((a) => a.kind === "photo_main") ? "photo_main" : "photo_detail";
        d.attachments.push({ fileId: nextId("f"), kind, fileName: `${d.identityKey}__${String(seq).padStart(2, "0")}.jpg`, swatch: "#6E7C8C", sizeKb: 900, uploadedBy: currentUser().name, uploadedAt: now() });
        store.inbox.unshift({ inboxId: nextId("ib"), fileName: `${d.identityKey}__${String(seq).padStart(2, "0")}.jpg`, zipName, parsedSn: d.identityKey, parsedSeq: seq, parsedKind: kind, matchMethod: "filename", confidence: 1, status: "matched", matchedDossierId: d.dossierId });
        recomputeStatus(d);
      }
    }
    audit("zip_upload", zipName, `上传 ${count} 个文件：匹配 ${matched}，待匹配 ${pending}`);
    notify();
    return { matched, pending, duplicate: 0 };
  },
);
export const listInbox = endpoint<[], InboxItem[]>(
  { method: "GET", path: "/api/attachments/inbox", summary: "待匹配收件箱（含已匹配 / 重复的历史）", pages: ["上传与收件箱"], response: "InboxItem[]" },
  () => store.inbox,
);
export const resolveInbox = endpoint<[string, { dossierId?: string; reject?: boolean }], InboxItem>(
  { method: "POST", path: "/api/attachments/inbox/{inboxId}/resolve", summary: "手工指派到档案或拒绝", pages: ["上传与收件箱"], request: "{ dossierId?, kind?, reject? }", response: "InboxItem" },
  (inboxId, { dossierId, reject }) => {
    const it = store.inbox.find((x) => x.inboxId === inboxId);
    if (!it) throw new ApiError("收件箱项不存在");
    if (reject) {
      it.status = "rejected";
    } else if (dossierId) {
      const d = findDossier(dossierId);
      const kind: FileKind = d.attachments.some((a) => a.kind === "photo_main") ? "photo_detail" : "photo_main";
      d.attachments.push({ fileId: nextId("f"), kind, fileName: it.fileName, swatch: "#8C6E7C", sizeKb: 900, uploadedBy: currentUser().name, uploadedAt: now() });
      it.status = "matched";
      it.matchMethod = "manual";
      it.matchedDossierId = dossierId;
      pushTimeline(d, "attachment", `收件箱手工指派 ${it.fileName}`);
      recomputeStatus(d);
    }
    notify();
    return it;
  },
);

// ---------- 型号与参考价 ----------
export const refreshPriceRef = endpoint<[string], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/price-ref/refresh", summary: "按当前价格库版本重算该档案的参考价快照", pages: ["档案详情", "打扮工作台"], response: "Dossier", notes: "价格来源是本地导入的公司销售订单价格库（317 个有效 PN），不调任何外部系统；价格库有新批次时按 PN 去重批量重算" },
  (id) => {
    const d = findDossier(id);
    if (d.priceRef) {
      d.priceRef = { ...d.priceRef, refId: nextId("ref"), fetchedAt: now() };
    }
    pushTimeline(d, "price_refresh", "刷新参考价快照");
    notify();
    return d;
  },
);

// ---------- 价格库（本地导入公司销售订单，替代 it-spareparts 只读接口） ----------
export interface PriceBookEntry {
  pnStd: string;
  brand: string;
  description: string;
  /** 成交单价中位数；null = 该 PN 一笔成交都没有 */
  medianPrice: number | null;
  sampleCount: number;
  channel: string;
  taxRate: number;
  basis: "ex_tax" | "inc_tax";
  manual?: boolean;
  manualReason?: string;
  poolCount: number;
}
/** 原型期价格库直接由 CATALOG 派生；后端就绪后是一张 (pn_std, 渠道, 单价, 含税标志, 数量, 订单日期, 订单号) 表。 */
const manualPrices = new Map<string, { price: number; reason: string }>();
function priceBookEntries(): PriceBookEntry[] {
  return CATALOG.map((p) => {
    const m = manualPrices.get(p.pnStd);
    return {
      pnStd: p.pnStd,
      brand: p.brand,
      description: p.description,
      medianPrice: m ? m.price : p.refPrice,
      sampleCount: m ? 0 : p.refSamples,
      channel: m ? "人工定价" : p.refChannel,
      taxRate: p.refTaxRate,
      basis: "ex_tax" as const,
      manual: !!m,
      manualReason: m?.reason,
      poolCount: p.poolCount,
    };
  });
}

export const importPriceBook = endpoint<[{ fileName: string; sizeKb: number }], ImportBatch>(
  {
    method: "POST",
    path: "/api/imports/price-book",
    summary: "上传销售订单.xlsx 建立 2C 价格库：只抽 PN → 单价 / 含税标志 / 数量 / 订单日期，不建档",
    pages: ["导入中心"],
    request: "multipart: file, Idempotency-Key",
    response: "ImportBatch(docType=sales_order_pricebook, report.priceBook)",
    notes:
      "复用同一套双表头解析器（815 行 0.68 秒）。客户名列在导入时归一为渠道标签「闲鱼 / 淘宝 / 企业客户」并丢弃姓名 —— 真实客户名就是本公司销售的姓名，绝不入库。实测 317 个 PN 有有效单价，闲鱼 / 淘宝行恒「不含税·税率 0%」，企业客户行恒「含税·13%」，跨口径比较前统一折未税。",
  },
  ({ fileName, sizeKb }) => {
    const template = store.batches.find((b) => b.docType === "sales_order_pricebook");
    if (!template) throw new ApiError("价格库模板批次不存在");
    const batch: ImportBatch = {
      ...template,
      batchId: nextId("pb"),
      fileName,
      fileHash: Array.from({ length: 64 }, () => "0123456789abcdef"[Math.floor(Math.random() * 16)]).join(""),
      sizeKb,
      uploadedBy: currentUser().name,
      createdAt: now(),
      appliedAt: now(),
      status: "applied",
      candidateRows: [],
      createdDossierIds: [],
    };
    store.batches.unshift(batch);
    audit("price_book_import", batch.batchId, `导入 ${fileName}，价格库 ${batch.report.priceBook?.pnWithPrice ?? 0} 个 PN`);
    notify();
    return batch;
  },
);

export const listPriceBook = endpoint<[{ q?: string; onlyMissing?: boolean } | undefined], PriceBookEntry[]>(
  {
    method: "GET",
    path: "/api/price-book",
    summary: "价格库浏览：按 PN 搜索，可只看无成交记录的 PN",
    pages: ["导入中心", "档案详情", "统计"],
    request: "query: pn, onlyMissing, page, pageSize",
    response: "{ items: PriceBookEntry[], total }",
  },
  (f = {}) =>
    priceBookEntries().filter((e) => {
      if (f.onlyMissing && e.medianPrice !== null) return false;
      if (f.q && !`${e.pnStd} ${e.brand} ${e.description}`.toLowerCase().includes(f.q.toLowerCase())) return false;
      return true;
    }),
);

export interface PriceBookCoverage {
  pnWithPrice: number;
  poolTotal: number;
  hit: number;
  miss: number;
  topMissing: { pnStd: string; description: string; poolCount: number }[];
}
export const getPriceBookCoverage = endpoint<[], PriceBookCoverage>(
  {
    method: "GET",
    path: "/api/price-book/coverage",
    summary: "价格库覆盖率：候选池命中 / 未命中件数与 Top 未命中 PN",
    pages: ["导入中心", "统计"],
    response: "PriceBookCoverage",
    notes: "实测命中 1,536 / 未命中 1,560（49.6%）。PN 归一化（U+2011→-、大小写、固件版本尾串）实测**不提升**覆盖率，未命中是目录缺口不是脏数据。",
  },
  () => {
    const entries = priceBookEntries();
    const missing = entries.filter((e) => e.medianPrice === null).sort((a, b) => b.poolCount - a.poolCount);
    return {
      pnWithPrice: 317,
      poolTotal: 3096,
      hit: 1536,
      miss: 1560,
      topMissing: missing.slice(0, 8).map((e) => ({ pnStd: e.pnStd, description: e.description, poolCount: e.poolCount })),
    };
  },
);

export const setManualPrice = endpoint<[string, { price: number; reason: string }], PriceBookEntry>(
  {
    method: "POST",
    path: "/api/price-book/{pn}/manual",
    summary: "给未命中的 PN 人工定一个参考价（带理由与有效期）",
    pages: ["档案详情", "导入中心"],
    request: "{ price, reason, validUntil? }",
    response: "PriceBookEntry",
    notes: "覆盖候选池 50.4% 无任何内部成交价的件（含 26 张仍在库的 NVIDIA 计算卡，公司内部一次成交价都没有）。成交回填时首次成交价也会写回价格库自我扩充。",
  },
  (pn, { price, reason }) => {
    const e = priceBookEntries().find((x) => x.pnStd.toLowerCase() === pn.toLowerCase());
    if (!e) throw new ApiError("价格库里没有这个 PN");
    if (!(price > 0)) throw new ApiError("参考价必须大于 0");
    if (reason.trim().length < 4) throw new ApiError("请写清定价依据（至少 4 字）");
    manualPrices.set(e.pnStd, { price, reason });
    audit("price_manual", e.pnStd, `人工参考价 ¥${price}：${reason}`);
    notify();
    return priceBookEntries().find((x) => x.pnStd === e.pnStd)!;
  },
);

export const importMasterDict = endpoint<[{ fileName: string; sizeKb: number }], { brands: number; majors: number; minors: number; resolvedPool: number; poolTotal: number }>(
  {
    method: "POST",
    path: "/api/imports/master-dict",
    summary: "上传发货单 / 销售订单，只抽 ObjectID → 品牌 / 产品大类 / 产品小类中文名映射，不建档",
    pages: ["导入中心", "系统设置"],
    request: "multipart: file",
    response: "{ brands, majors, minors, resolvedPool, poolTotal }",
    notes:
      "入库单明细只给大类 / 小类 / 品牌的 ObjectID（明细列 .F0000082/83/84/85），不给中文名；发货单与销售订单才有中文名。实测发货单可学出 594 个 PN → 51 品牌 / 16 大类 / 42 小类；候选池行级可映射随匹配口径为 2,199/3,096（PN 精确，71.0%）~ 2,876/3,096（品牌 token 宽松，92.9%），KPI 必须标注口径。发货单学不到新品牌与新小类，仍需甲方再导一份产品档案对象。",
  },
  ({ fileName }) => {
    audit("master_dict_import", fileName, "导入主数据字典：品牌 51 / 大类 16 / 小类 42");
    notify();
    return { brands: 51, majors: 16, minors: 42, resolvedPool: 3087, poolTotal: 3096 };
  },
);

// ---------- 打扮与准备包 ----------
export const runDressing = endpoint<[string, { useLlm: boolean; webEnrich: boolean }], Dossier>(
  {
    method: "POST",
    path: "/api/dossiers/{dossierId}/dressing/run",
    summary: "生成一版打扮草稿：文案（LLM / 模板）+ 联网补全（带来源 URL）+ 海报 + 报告合并 PDF",
    pages: ["打扮工作台", "档案详情"],
    request: "{ useLlm, webEnrich }",
    response: "Dossier（新增 CopyVersion 与 KitVersion(draft)）",
    notes: "异步任务；未配置 key 自动降级为模板；每次重跑新版本",
  },
  (id, opt) => {
    const d = findDossier(id);
    const p = d.part;
    const grade = d.inspection?.conditionGrade ?? "功能件";
    const version = d.copies.length + 1;
    const specText = p ? Object.values(p.specs).join(" ") : "";
    const useLlm = opt.useLlm && store.settings.llmEnabled;
    const copy: CopyVersion = {
      copyId: nextId("cp"),
      version,
      title: `${grade} ${p?.brand ?? ""} ${d.pnStd} ${specText}`.trim().slice(0, 30),
      description: [
        `【主体信息】${p?.description ?? d.pnStd}，原厂 PN ${d.pnStd}。`,
        `【成色定义】${grade}${d.inspection?.defects.length ? "，已知瑕疵：" + d.inspection.defects.map((x) => x.desc).join("、") : "，无明显瑕疵"}。`,
        `【版本配置】${p ? Object.entries(p.specs).map(([k, v]) => `${k}: ${v}`).join("，") : "见图"}。`,
        `【来源渠道】公司自有退回件，来源单据编号 ${d.sourceRef.headNo}，入库日期 ${d.h3InboundDate}。`,
        `【配件清单】仅主体。`,
        `【已知异常】${d.h3FaultDesc || "无"}。`,
        `【交付方式】一件一链接，实物拍摄，发货前复测通电。`,
      ].join("\n"),
      keywords: [p?.brand ?? "", d.pnStd, p?.categoryMinor ?? "", grade, "服务器配件", "拆机"].filter(Boolean),
      categoryPath: `电脑硬件 > ${p?.categoryMajor ?? "配件"}`,
      generatedBy: useLlm ? "llm" : "template",
      llmModel: useLlm ? "deepseek-chat" : undefined,
      webSources: opt.webEnrich && store.settings.webEnrichEnabled && p ? [
        { url: `https://www.${p.brand.toLowerCase().replace(/[^a-z]/g, "")}.com/spec/${p.pnStd}`, usedFor: "spec", excerpt: `${p.description} 官方规格` },
        { url: "https://www.goofish.com/search?q=" + encodeURIComponent(p.pnStd), usedFor: "wording", excerpt: "同款在售常用描述：企业级、拆机、通电正常" },
      ] : [],
      sensitiveHits: [],
      createdBy: "系统",
      createdAt: now(),
    };
    d.copies.push(copy);
    if (!d.attachments.some((a) => a.kind === "poster")) d.attachments.push({ fileId: nextId("f"), kind: "poster", fileName: `${d.identityKey}__poster.jpg`, swatch: "#4F6D8F", sizeKb: 600, uploadedBy: "系统", uploadedAt: now() });
    if (!d.attachments.some((a) => a.kind === "report_bundle")) d.attachments.push({ fileId: nextId("f"), kind: "report_bundle", fileName: `${d.identityKey}__bundle.pdf`, swatch: "#7C8C6E", sizeKb: 2200, uploadedBy: "系统", uploadedAt: now() });
    d.kits.forEach((k) => {
      if (k.status === "ready" || k.status === "draft") k.status = "superseded";
    });
    const kit: KitVersion = {
      kitVersionId: nextId("kit"),
      version: d.kits.length + 1,
      copyId: copy.copyId,
      imageFileIds: d.attachments.filter((a) => a.kind.startsWith("photo")).map((a) => a.fileId).slice(0, 9),
      posterFileId: d.attachments.find((a) => a.kind === "poster")?.fileId,
      reportBundleFileId: d.attachments.find((a) => a.kind === "report_bundle")?.fileId,
      status: "draft",
      checklist: { title: null, description: null, defects: null, sensitive_words: null, images_match: null },
      sensitiveHits: [],
      sourceEvidencePublic: `公司自有退回件，来源单据编号 ${d.sourceRef.headNo}，入库日期 ${d.h3InboundDate}`,
      createdAt: now(),
    };
    d.kits.push(kit);
    pushTimeline(d, "dressing", `打扮 v${version}：${useLlm ? "LLM 文案" : "模板文案"}${copy.webSources.length ? "、联网补全 " + copy.webSources.length + " 条来源" : ""}、海报、报告合并 PDF`);
    recomputeStatus(d);
    notify();
    return d;
  },
);
export const saveCopy = endpoint<[string, { title: string; description: string; keywords: string[] }], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/copies", summary: "人工修改文案 → 新版本（manual），旧版本保留", pages: ["打扮工作台"], request: "{ title, description, keywords, basedOnCopyId }", response: "Dossier" },
  (id, patch) => {
    const d = findDossier(id);
    const base = d.copies[d.copies.length - 1];
    const sensitiveHits = ["微信", "QQ", "电话", "加我"].filter((w) => patch.description.includes(w) || patch.title.includes(w));
    const copy: CopyVersion = { ...base, copyId: nextId("cp"), version: d.copies.length + 1, ...patch, generatedBy: "manual", llmModel: undefined, sensitiveHits, createdBy: currentUser().name, createdAt: now() };
    d.copies.push(copy);
    const kit = d.kits.find((k) => k.status === "ready" || k.status === "draft");
    if (kit) {
      kit.copyId = copy.copyId;
      kit.sensitiveHits = sensitiveHits;
    }
    pushTimeline(d, "copy_manual", `人工修改文案，生成 v${copy.version}`);
    recomputeStatus(d);
    notify();
    return d;
  },
);
export const toggleChecklist = endpoint<[string, string, keyof KitVersion["checklist"]], Dossier>(
  { method: "POST", path: "/api/kits/{kitVersionId}/checklist/{key}", summary: "勾选 / 取消五项质量勾选之一（徽标，默认不作可领前置）", pages: ["打扮工作台", "准备包"], request: "{ checked }", response: "KitVersion" },
  (id, kitId, key) => {
    const d = findDossier(id);
    const kit = d.kits.find((k) => k.kitVersionId === kitId);
    if (!kit) throw new ApiError("准备包版本不存在");
    kit.checklist[key] = kit.checklist[key] ? null : { checkedBy: currentUser().name, at: now() };
    recomputeStatus(d);
    notify();
    return d;
  },
);
export const reorderKitImages = endpoint<[string, string, string[]], Dossier>(
  { method: "PUT", path: "/api/kits/{kitVersionId}/images", summary: "调整准备包图片顺序（首图=主图）", pages: ["准备包"], request: "{ imageFileIds: string[] }", response: "KitVersion" },
  (id, kitId, ids) => {
    const d = findDossier(id);
    const kit = d.kits.find((k) => k.kitVersionId === kitId);
    if (!kit) throw new ApiError("准备包版本不存在");
    kit.imageFileIds = ids;
    notify();
    return d;
  },
);
export const downloadKit = endpoint<[string, string], { url: string }>(
  { method: "GET", path: "/api/kits/{kitVersionId}/bundle", summary: "下载准备包 zip（copy.txt + images + poster + report.pdf + price_ref.md）", pages: ["准备包"], response: "302 → 短期签名下载地址；写下载审计" },
  (id, kitId) => {
    const d = findDossier(id);
    audit("download", d.dossierNo, `下载准备包 ${kitId}`);
    return { url: `/download/${kitId}.zip?t=mock` };
  },
);

// ---------- 领单 ----------
export const claimDossier = endpoint<[string, string?], Dossier>(
  { method: "POST", path: "/api/dossiers/{dossierId}/claims", summary: "「我来卖」登记领单（允许多人并列，同一人一条有效）", pages: ["可领清单", "档案详情"], request: "{ note? }", response: "Dossier", notes: "不做先到先得锁定；数据库只约束 (dossier, user) 一条有效" },
  (id, note) => {
    const d = findDossier(id);
    if (!["ready", "claimed"].includes(d.status)) throw new ApiError("只有可领 / 已领状态的档案可以认领");
    const u = currentUser();
    if (activeClaims(d).some((c) => c.claimantUserId === u.userId)) throw new ApiError("你已经领过这件了");
    d.claims.push({ claimId: nextId("cl"), dossierId: id, claimantUserId: u.userId, claimantName: u.name, status: "active", claimedVia: "self", note, claimedAt: now() });
    d.status = "claimed";
    pushTimeline(d, "claimed", `点「我来卖」认领${note ? "：" + note : ""}`);
    notify();
    return d;
  },
);
export const withdrawClaim = endpoint<[string, string, string?], Dossier>(
  { method: "POST", path: "/api/claims/{claimId}/withdraw", summary: "放弃领单；档案无任何有效领单时回到可领", pages: ["我领的", "档案详情"], request: "{ reason? }", response: "Dossier" },
  (id, claimId, reason) => {
    const d = findDossier(id);
    const c = d.claims.find((x) => x.claimId === claimId);
    if (!c || c.status !== "active") throw new ApiError("领单不存在或已关闭");
    c.status = "withdrawn";
    c.closedAt = now();
    c.closeReason = reason;
    pushTimeline(d, "withdrawn", `${c.claimantName} 放弃领单${reason ? "：" + reason : ""}`);
    if (!activeClaims(d).length && d.status === "claimed") d.status = "ready";
    notify();
    return d;
  },
);
export const transferClaim = endpoint<[string, string, string], Dossier>(
  { method: "POST", path: "/api/claims/{claimId}/transfer", summary: "转让给同事（单步生效，受让人可再放弃）", pages: ["我领的", "档案详情"], request: "{ toUserId }", response: "Dossier" },
  (id, claimId, toUserId) => {
    const d = findDossier(id);
    const c = d.claims.find((x) => x.claimId === claimId);
    if (!c || c.status !== "active") throw new ApiError("领单不存在或已关闭");
    const to = store.users.find((u) => u.userId === toUserId)!;
    c.status = "transferred";
    c.closedAt = now();
    d.claims.push({ claimId: nextId("cl"), dossierId: id, claimantUserId: to.userId, claimantName: to.name, status: "active", claimedVia: "transfer", claimedAt: now(), note: `由 ${c.claimantName} 转让` });
    pushTimeline(d, "transferred", `${c.claimantName} 转让给 ${to.name}`);
    notify();
    return d;
  },
);
export const adminReleaseClaim = endpoint<[string, string, string], Dossier>(
  { method: "POST", path: "/api/claims/{claimId}/admin-release", summary: "管理员登记线下结果：释放某人的领单（理由必填，只为留痕）", pages: ["档案详情"], request: "{ reason(≥4 字) }", response: "Dossier", notes: "不是裁决；批量改派见 /api/claims/bulk-reassign" },
  (id, claimId, reason) => {
    if (currentUser().role !== "admin") throw new ApiError("需要管理员");
    if (reason.trim().length < 4) throw new ApiError("理由至少 4 个字");
    const d = findDossier(id);
    const c = d.claims.find((x) => x.claimId === claimId);
    if (!c || c.status !== "active") throw new ApiError("领单不存在或已关闭");
    c.status = "closed_by_admin";
    c.closedAt = now();
    c.closeReason = reason;
    pushTimeline(d, "admin_released", `管理员释放 ${c.claimantName} 的领单：${reason}`);
    if (!activeClaims(d).length && d.status === "claimed") d.status = "ready";
    notify();
    return d;
  },
);

// ---------- 成交 ----------
export const fillDeal = endpoint<[string, { soldByUserId: string; soldPrice: number; soldAt: string; buyerNote: string; channel: "xianyu" | "taobao" | "other"; channelAccountText?: string; listPrice?: number }], Dossier>(
  {
    method: "POST",
    path: "/api/dossiers/{dossierId}/deal",
    summary: "成交回填：档案→已售出；其余领单自动 closed_by_sale；卖出人无领单则自动补 admin_reassign 领单",
    pages: ["成交回填", "我领的", "档案详情"],
    request: "{ soldByUserId, soldPrice(必填,2C 实收价 / 未税), soldAt, buyerNote(不存手机号), channel: xianyu|taobao|other, channelAccountText(渠道账号别名 XY-01…/TB-01…), listPrice? }",
    response: "Dossier（含 Deal）",
    notes:
      "闲鱼 / 淘宝渠道恒不含税，回填价即实收价，不要按含税录。渠道账号用别名（XY-01…/TB-01…），账号原名含员工姓名，不入库。成交价同时写回价格库，扩充未命中 PN 的参考。",
  },
  (id, input) => {
    const d = findDossier(id);
    if (!["ready", "claimed"].includes(d.status)) throw new ApiError("只有可领 / 已领状态可回填成交");
    if (!(input.soldPrice > 0)) throw new ApiError("成交价必填");
    const seller = store.users.find((u) => u.userId === input.soldByUserId);
    if (!seller) throw new ApiError("卖出人不存在");
    let sellerClaim = activeClaims(d).find((c) => c.claimantUserId === seller.userId);
    if (!sellerClaim) {
      sellerClaim = { claimId: nextId("cl"), dossierId: id, claimantUserId: seller.userId, claimantName: seller.name, status: "active", claimedVia: "admin_reassign", claimedAt: now(), note: "成交回填自动补领单" };
      d.claims.push(sellerClaim);
      pushTimeline(d, "admin_reassigned", `卖出人 ${seller.name} 无领单，系统自动补一条领单（登记事实，不是裁决）`);
    }
    const deal: Deal = {
      dealId: nextId("dl"),
      dealNo: `SS-${now().slice(0, 10).replace(/-/g, "")}-${String(store.dossiers.filter((x) => x.deal).length + 1).padStart(4, "0")}`,
      dossierId: id,
      soldByUserId: seller.userId,
      soldByName: seller.name,
      soldPrice: input.soldPrice,
      soldAt: input.soldAt,
      buyerNote: input.buyerNote,
      channel: input.channel,
      channelAccountText: input.channelAccountText,
      listPrice: input.listPrice,
      status: "sold",
      filledBy: currentUser().name,
      filledAt: now(),
    };
    d.deal = deal;
    activeClaims(d).forEach((c) => {
      c.status = "closed_by_sale";
      c.closedAt = now();
      c.closeReason = c.claimantUserId === seller.userId ? "本人售出" : `已由 ${seller.name} 售出`;
    });
    d.status = "sold";
    pushTimeline(d, "sold", `成交回填 ¥${deal.soldPrice}，卖出人 ${seller.name}，${deal.buyerNote}`);
    notify();
    return d;
  },
);
export const cancelDeal = endpoint<[string, string], Dossier>(
  { method: "POST", path: "/api/deals/{dealId}/cancel", summary: "成交撤销（需理由），档案回已领；其余已关闭领单不恢复", pages: ["档案详情"], request: "{ reason }", response: "Dossier" },
  (id, reason) => {
    const d = findDossier(id);
    if (!d.deal || d.status !== "sold") throw new ApiError("无成交可撤销");
    d.deal.status = "cancelled";
    d.deal.cancelReason = reason;
    const sellerClaim = d.claims.find((c) => c.claimId && c.claimantUserId === d.deal!.soldByUserId && c.status === "closed_by_sale");
    if (sellerClaim) {
      sellerClaim.status = "active";
      sellerClaim.closedAt = undefined;
      sellerClaim.closeReason = undefined;
    }
    d.status = "claimed";
    pushTimeline(d, "deal_cancelled", `成交撤销：${reason}`);
    notify();
    return d;
  },
);

// ---------- 统计 / 设置 / 审计 ----------
export interface Stats {
  byStatus: Record<DossierStatus, number>;
  soldThisMonth: number;
  revenueThisMonth: number;
  bySeller: { name: string; count: number; revenue: number }[];
  byPart: { pnStd: string; brand: string; inStock: number; sold: number; avgSold: number | null; refSale: number | null }[];
  longClaimed: { dossierNo: string; claimant: string; days: number }[];
}
export const getStats = endpoint<[], Stats>(
  { method: "GET", path: "/api/stats/overview", summary: "统计视图：在册 / 可领 / 已领 / 已售出、按人、按型号、长期未售", pages: ["统计"], response: "Stats", notes: "M1；只展示，不算财务毛利" },
  () => {
    const byStatus: Record<DossierStatus, number> = { enrich: 0, ready: 0, claimed: 0, sold: 0, closed: 0, void: 0 };
    store.dossiers.forEach((d) => (byStatus[d.status] += 1));
    const sold = store.dossiers.filter((d) => d.deal?.status === "sold");
    const bySellerMap = new Map<string, { count: number; revenue: number }>();
    sold.forEach((d) => {
      const s = bySellerMap.get(d.deal!.soldByName) ?? { count: 0, revenue: 0 };
      s.count += 1;
      s.revenue += d.deal!.soldPrice;
      bySellerMap.set(d.deal!.soldByName, s);
    });
    const byPartMap = new Map<string, { brand: string; inStock: number; sold: number; prices: number[]; refSale: number | null }>();
    store.dossiers.forEach((d) => {
      const s = byPartMap.get(d.pnStd) ?? { brand: d.part?.brand ?? "", inStock: 0, sold: 0, prices: [], refSale: d.priceRef?.metrics.find((m) => m.metric === "ref_sale_price")?.value ?? null };
      if (["enrich", "ready", "claimed"].includes(d.status)) s.inStock += 1;
      if (d.deal?.status === "sold") {
        s.sold += 1;
        s.prices.push(d.deal.soldPrice);
      }
      byPartMap.set(d.pnStd, s);
    });
    const longClaimed = store.dossiers
      .filter((d) => d.status === "claimed")
      .map((d) => {
        const c = activeClaims(d)[0];
        return { dossierNo: d.dossierNo, claimant: activeClaims(d).map((x) => x.claimantName).join("、"), days: Math.floor((Date.now() - new Date(c.claimedAt).getTime()) / 86400000) };
      })
      .filter((x) => x.days >= store.settings.longUnsoldDays)
      .sort((a, b) => b.days - a.days);
    return {
      byStatus,
      soldThisMonth: sold.length,
      revenueThisMonth: sold.reduce((s, d) => s + d.deal!.soldPrice, 0),
      bySeller: [...bySellerMap.entries()].map(([name, v]) => ({ name, ...v })).sort((a, b) => b.revenue - a.revenue),
      byPart: [...byPartMap.entries()].map(([pnStd, v]) => ({ pnStd, brand: v.brand, inStock: v.inStock, sold: v.sold, avgSold: v.prices.length ? Math.round(v.prices.reduce((a, b) => a + b, 0) / v.prices.length) : null, refSale: v.refSale })),
      longClaimed,
    };
  },
);
export const getSettings = endpoint<[], BusinessSettings>(
  { method: "GET", path: "/api/settings", summary: "单例业务设置", pages: ["系统设置", "导入中心"], response: "BusinessSettings" },
  () => store.settings,
);
export const updateSettings = endpoint<[Partial<BusinessSettings>], BusinessSettings>(
  { method: "PUT", path: "/api/settings", summary: "修改业务设置（候选判定规则 / 折价率 / 门槛开关 / 补全项 / 运费默认 / AI 开关）", pages: ["系统设置"], request: "Partial<BusinessSettings>", response: "BusinessSettings", notes: "管理员；每次变更写审计" },
  (patch) => {
    Object.assign(store.settings, patch);
    audit("settings_update", "系统设置", JSON.stringify(patch));
    store.dossiers.forEach((d) => recomputeStatus(d));
    notify();
    return store.settings;
  },
);
export const listAudit = endpoint<[number?], AuditLog[]>(
  { method: "GET", path: "/api/audit", summary: "审计日志", pages: ["系统设置"], request: "query: entity, actor, page", response: "AuditLog[]" },
  (limit = 50) => store.audit.slice(0, limit),
);
