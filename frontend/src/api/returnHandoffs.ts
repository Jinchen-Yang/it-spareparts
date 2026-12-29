import { api } from "../api";
import { receiptWriteConfig } from "./receiptWriteConfig";

export interface ReturnHandoff {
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

export interface ReceiptHandoffs {
  receipt_version: number;
  available_qty: number;
  unavailable_reason: string | null;
  handoffs: ReturnHandoff[];
}

const path = (receiptId: string) => `/maintenance/return-receipts/${encodeURIComponent(receiptId)}/handoffs`;

export const getReceiptHandoffs = (receiptId: string) =>
  api.get<ReceiptHandoffs>(path(receiptId), { timeout: 15000 });

interface Command {
  version: number;
  idempotency_key: string;
}

const handoffWriteConfig = () => ({
  timeout: 30000,
  ...receiptWriteConfig(),
});

export const createHandoff = (receiptId: string, input: Command & { qty: number }) =>
  api.post<ReturnHandoff>(path(receiptId), input, handoffWriteConfig());

export const withdrawHandoff = (receiptId: string, handoffId: string, input: Command) =>
  api.post<ReturnHandoff>(`${path(receiptId)}/${encodeURIComponent(handoffId)}/withdraw`, input, handoffWriteConfig());
