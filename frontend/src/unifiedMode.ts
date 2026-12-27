/// <reference types="vite/client" />

export function isUnifiedMode() {
  return import.meta.env.VITE_UNIFIED_MODE === "true";
}
