import { request } from "./client.ts";
import { endpoint } from "./registry.ts";
import type { Grade, PageResult } from "./types.ts";

interface Handoff {
  handoff_id: string;
  part_id: number;
  pn: string;
  condition: string | null;
  qty: number;
  received_qty: number;
  remaining_qty: number;
  status: "pending" | "partial" | "received" | "rejected" | "withdrawn";
  version: number;
  created_at: string;
  updated_at: string;
}

export interface ReturnHandoff extends Handoff { tracked: boolean | null }
interface HandoffResult extends Handoff { event_id: string; replayed: boolean }
interface RejectInput { request_id: string; version: number }
export interface ReceiveInput extends RejectInput { quantity: number; grade: Grade; serials: string[] }

const pages = ["库房管理"];
const notes = "仅商城管理员可用。统一返件交接扩展默认关闭，未启用时返回 404。";
const api = "/api/return-handoffs";
const path = (id: string) => api + "/" + encodeURIComponent(id);

export const listHandoffs = endpoint(
  { method: "GET", path: api, summary: "维保返件交接列表", pages, notes, request: "scope=open|all, page, page_size=20", response: "PageResult<ReturnHandoff>" },
  (scope: "open" | "all", page: number, signal?: AbortSignal) =>
    request<PageResult<ReturnHandoff>>(`${api}?scope=${scope}&page=${page}&page_size=20`, { signal }),
);

export const getHandoff = endpoint(
  { method: "GET", path: api + "/{handoff_id}", summary: "按原单核对交接进度", pages, notes, response: "ReturnHandoff" },
  (id: string) => request<ReturnHandoff>(path(id)),
);

export const receiveHandoff = endpoint(
  { method: "POST", path: api + "/{handoff_id}/receive", summary: "按实物分次核收至 HOLD", pages, notes: notes + "核收需启用商城库房。", request: "request_id, version, quantity, grade, serials", response: "HandoffResult" },
  (id: string, body: ReceiveInput) => request<HandoffResult>(path(id) + "/receive", { method: "POST", body }),
);

export const rejectHandoff = endpoint(
  { method: "POST", path: api + "/{handoff_id}/reject", summary: "拒收交接单全部余量", pages, notes, request: "request_id, version", response: "HandoffResult" },
  (id: string, body: RejectInput) => request<HandoffResult>(path(id) + "/reject", { method: "POST", body }),
);
