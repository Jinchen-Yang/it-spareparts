export interface PartImage { partId: string; thumbnailUrl: string | null; imageUrl: string | null }
export interface ArchivedPool { id: string; name: string; brand: string }
export interface HistoryEntry { id: string; action: string; actor: string; createdAt: string; modelId?: string; targetModelId?: string; partIds?: string[] }
export interface ExportInput { modelIds: string[]; partIds?: string[]; pendingIds?: string[]; memberKeys?: { modelId: string; partId: string }[]; includeImages: boolean; expectedRevision: number; plan?: Record<string, number> }
export interface PoolServices {
  readWorkbook?(file: File, signal: AbortSignal): Promise<{ text: string }>;
  images?(partIds: string[], signal: AbortSignal): Promise<{ items: PartImage[] }>;
  archives?(signal: AbortSignal): Promise<{ items: ArchivedPool[] }>;
  history?(signal: AbortSignal): Promise<{ items: HistoryEntry[] }>;
  exportWorkbook?(input: ExportInput, signal: AbortSignal): Promise<Blob>;
}
