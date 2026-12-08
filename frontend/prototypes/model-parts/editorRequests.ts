import { useEffect, useRef, useState } from "react";
import { exactPartsByPn, type FindCandidates } from "./operations";
import { key as normalizePn } from "./search";
import type { Part } from "./types";

export function errorText(error: unknown) {
  return error instanceof Error ? error.message : "请求未完成，请稍后重试。";
}

export function statusCode(error: unknown): number | undefined {
  if (!error || typeof error !== "object") return undefined;
  const source = error as { status?: number; response?: { status?: number } };
  return source.status ?? source.response?.status;
}

/** 确认期间禁用重复点击，关闭后不再用旧编辑器的回执切换页面。 */
export function useSubmission() {
  const mounted = useRef(false);
  const lock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  async function submit<T>(write: () => Promise<T>, saved: (receipt: T) => void, failed?: (cause: unknown) => void) {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError("");
    try {
      const result = await write();
      if (mounted.current) saved(result);
    } catch (cause) {
      if (mounted.current) {
        setError(errorText(cause));
        failed?.(cause);
      }
    } finally {
      lock.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  return { busy, error, setError, submit };
}

export function matchParts(parts: Part[], query: string) {
  const terms = normalizePn(query).split(/\s+/u).filter(Boolean);
  return parts.filter((part) => {
    const text = normalizePn([part.pn, ...part.aliases, part.name, part.category, ...part.specs].join(" "));
    return terms.every((term) => text.includes(term));
  });
}

/** 仅在编辑器可见、并有有效筛选时进行目录联想；取消过期输入及已关闭弹窗。 */
export function useCandidateLookup(find: FindCandidates | undefined, query: string, active: boolean, exact?: string) {
  const input = exact ?? query.trim();
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ key: string; parts: Part[]; error: string } | null>(null);
  const key = attempt + "/" + (exact === undefined ? "search:" : "pn:") + input;
  useEffect(() => {
    if (!find || !active || !input) return;
    const controller = new AbortController();
    setResult(null);
    const timer = window.setTimeout(async () => {
      try {
        const response = await find(exact === undefined ? { q: input } : { pns: [input] }, controller.signal);
        if (controller.signal.aborted) return;
        const parts = exact === undefined ? response.parts : exactPartsByPn([input], response).get(normalizePn(input))!;
        setResult({ key, parts, error: "" });
      } catch (cause) {
        if (!controller.signal.aborted) setResult({ key, parts: [], error: errorText(cause) });
      }
    }, exact === undefined ? 180 : 0);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [find, active, key, input, exact]);
  const match = active && result?.key === key ? result : null;
  return {
    parts: match?.parts ?? [],
    busy: Boolean(find && active && input && !match),
    error: match?.error ?? "",
    retry: () => setAttempt(previous => previous + 1),
  };
}
