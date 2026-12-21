export interface CompositionLine { partId: string; position: string; condition: string; quantity: number; unitPriceCents: number | null }
export interface PartImage { partId: string; thumbnailUrl: string | null; imageUrl: string | null }
export interface ArchivedPool { id: string; name: string; brand: string }
export interface HistoryEntry { id: string; action: string; actor: string; createdAt: string; modelId?: string; targetModelId?: string; partIds?: string[] }
export interface ExportMemberKey {
  modelId: string;
  partId: string;
  membershipVersion?: string;
  groupName?: string | null;
  majorCategory?: string;
  category?: string;
}
export interface ExportInput { modelIds: string[]; partIds?: string[]; pendingIds?: string[]; memberKeys?: ExportMemberKey[]; includeImages: boolean; expectedRevision: number; composition?: CompositionLine[] }
import type { GuideImages } from "./PoolGuide";

export interface PoolServices {
  guideImages?: GuideImages;
  readWorkbook?(file: File, signal: AbortSignal): Promise<{ text: string }>;
  images?(partIds: string[], signal: AbortSignal): Promise<{ items: PartImage[] }>;
  archives?(signal: AbortSignal): Promise<{ items: ArchivedPool[] }>;
  history?(signal: AbortSignal): Promise<{ items: HistoryEntry[] }>;
  exportWorkbook?(input: ExportInput, signal: AbortSignal): Promise<Blob>;
}
