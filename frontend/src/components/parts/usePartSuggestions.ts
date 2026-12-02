import { useCallback, useEffect, useRef, useState } from "react";
import { suggestParts, type PartSuggestion } from "../../api/search";
import { parseApiError, type ApiErrorInfo } from "../../utils/apiError";

type Result =
  | { status: "idle" | "loading" }
  | { status: "ready"; query: string; items: PartSuggestion[] }
  | { status: "error"; error: ApiErrorInfo };

const idle: Result = { status: "idle" };

/** Shared lookup for LivePartSearch and editable table cells with their own popup. */
export function usePartSuggestions(limit: number, minChars = 1) {
  const [result, setResult] = useState<Result>(idle);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const controller = useRef<AbortController | null>(null);

  const cancel = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
    controller.current?.abort();
    controller.current = null;
  }, []);
  useEffect(() => cancel, [cancel]);

  const reset = useCallback(() => {
    cancel();
    setResult(idle);
  }, [cancel]);

  const search = useCallback((query: string, immediate = false) => {
    cancel();
    const length = Array.from(query.trim()).length;
    if (!length || length < minChars) {
      setResult(idle);
      return false;
    }
    setResult({ status: "loading" });
    const run = async () => {
      timer.current = null;
      const current = new AbortController();
      controller.current = current;
      try {
        const items = await suggestParts(query, limit, current.signal);
        if (controller.current === current) setResult({ status: "ready", query, items });
      } catch (error) {
        if (controller.current === current) {
          setResult({ status: "error", error: parseApiError(error, "联想加载失败，请重试") });
        }
      }
    };
    if (immediate) void run();
    else timer.current = setTimeout(run, length === 1 ? 300 : 150);
    return true;
  }, [cancel, limit, minChars]);

  return { result, reset, search };
}
