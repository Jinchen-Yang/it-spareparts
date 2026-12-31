import React, { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Table } from "antd";
import type { TableProps } from "antd";
import { Resizable, type ResizeCallbackData } from "react-resizable";

/**
 * 可拖拽列宽的 AntD Table 封装（解决"表头不能拖、内容显示不全"）。
 *
 * - 拖动表头右边界即可改列宽（react-resizable 标准做法）。
 * - 拖动中的宽度更新按动画帧合并（见 onResize），避免每个 mousemove 整表重渲染。
 * - 没设 width 的列自动补默认宽（文字列更宽），这样截断列也能被拉宽。
 * - scroll.x 按各列宽之和自动算 → 列多 / 拉宽后横向滚动，绝不裁切。
 * - 分组表头（多级 columns.children）递归处理，只让叶子列可拖。
 * - fixed 列保持 sticky、不参与拖拽（避免覆盖其定位），用户主要拖中间内容列。
 * - 传 storageKey 则把列宽持久化到 localStorage，刷新后保留。
 *
 * 用法：把页面里的 <Table .../> 换成 <ResizableTable storageKey="xxx" .../>，其余 props 不变。
 */

const MIN_WIDTH = 60;

// 非可视环境（个别测试 jsdom 不开 pretendToBeVisual）没有 rAF，退化为 16ms 定时器。
const requestFrame: (cb: FrameRequestCallback) => number =
  typeof requestAnimationFrame === "function"
    ? (cb) => requestAnimationFrame(cb)
    : (cb) => window.setTimeout(() => cb(performance.now()), 16);
const cancelFrame: (id: number) => void =
  typeof cancelAnimationFrame === "function" ? (id) => cancelAnimationFrame(id) : (id) => window.clearTimeout(id);

type AnyColumn = any;

const seedWidth = (c: AnyColumn): number =>
  typeof c.width === "number" ? c.width : c.ellipsis ? 240 : 160;

const leafKey = (c: AnyColumn, path: string): string => {
  const k = c.key ?? (Array.isArray(c.dataIndex) ? c.dataIndex.join(".") : c.dataIndex);
  return k != null ? String(k) : path;
};

// 收集所有叶子列 key（用于签名：列集变化时重新 seed 宽度）
const collectKeys = (cols: AnyColumn[], prefix = ""): string[] => {
  const out: string[] = [];
  cols.forEach((c, i) => {
    const path = `${prefix}${i}`;
    if (c.children?.length) out.push(...collectKeys(c.children, `${path}-`));
    else out.push(leafKey(c, path));
  });
  return out;
};

const ResizableTitle: React.FC<any> = (props) => {
  const { onResize, width, ...rest } = props;
  if (typeof width !== "number") return <th {...rest} />; // fixed / 无宽列：原样
  return (
    <Resizable
      width={width}
      height={0}
      handle={
        <span
          className="rt-resize-handle"
          onClick={(e) => e.stopPropagation()} // 不触发该列排序
        />
      }
      onResize={onResize}
      draggableOpts={{ enableUserSelectHack: false }}
    >
      <th {...rest} />
    </Resizable>
  );
};

const readStored = (key: string): Record<string, number> => {
  try {
    return JSON.parse(localStorage.getItem(`rtw:${key}`) || "{}");
  } catch {
    return {};
  }
};
const writeStored = (key: string, w: Record<string, number>) => {
  try {
    localStorage.setItem(`rtw:${key}`, JSON.stringify(w));
  } catch {
    /* 忽略（隐私模式等） */
  }
};

export interface ResizableTableProps<T> extends TableProps<T> {
  /** 设了则把各列宽度持久化到 localStorage（按此 key 隔离不同表）。 */
  storageKey?: string;
}

export default function ResizableTable<T extends object = any>({
  columns = [],
  components,
  scroll,
  storageKey,
  ...rest
}: ResizableTableProps<T>) {
  const baseColumns = columns as AnyColumn[];
  const signature = useMemo(() => collectKeys(baseColumns).join("|"), [baseColumns]);

  const [widths, setWidths] = useState<Record<string, number>>({});

  const current = useRef({ storageKey, widths });
  const frame = useRef<number | null>(null);
  const pending = useRef(new Map<string, number>());

  // 同一张表增删列时保留已有宽度。切换表格时仅使用对应存储与默认值。
  useLayoutEffect(() => {
    const stored = storageKey ? readStored(storageKey) : {};
    const previous = current.current.storageKey === storageKey ? current.current.widths : {};
    const next: Record<string, number> = {};
    const seed = (cols: AnyColumn[], prefix = "") =>
      cols.forEach((c, i) => {
        const path = `${prefix}${i}`;
        if (c.children?.length) return seed(c.children, `${path}-`);
        const key = leafKey(c, path);
        next[key] = stored[key] ?? previous[key] ?? seedWidth(c);
      });
    seed(baseColumns);
    current.current = { storageKey, widths: next };
    setWidths(next);

    // 列集或表格已变化，旧帧不能覆盖新表。
    return () => {
      if (frame.current !== null) cancelFrame(frame.current);
      frame.current = null;
      pending.current.clear();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signature, storageKey]);

  // 每列保留帧内的最后一次拖动，整张表每帧只提交一次。
  const flushResize = useCallback(() => {
    frame.current = null;
    const { widths: previous, storageKey: key } = current.current;
    let next = previous;
    pending.current.forEach((width, column) => {
      if (previous[column] === width) return;
      if (next === previous) next = { ...previous };
      next[column] = width;
    });
    pending.current.clear();
    if (next === previous) return;
    current.current.widths = next;
    setWidths(next);
    if (key) writeStored(key, next);
  }, []);

  const onResize = useCallback(
    (key: string) => (_e: React.SyntheticEvent, { size }: ResizeCallbackData) => {
      pending.current.set(key, Math.max(MIN_WIDTH, Math.round(size.width)));
      if (frame.current === null) frame.current = requestFrame(flushResize);
    },
    [flushResize],
  );

  const wrap = useCallback(
    (cols: AnyColumn[], prefix = ""): AnyColumn[] =>
      cols.map((c, i) => {
        const path = `${prefix}${i}`;
        if (c.children?.length) return { ...c, children: wrap(c.children, `${path}-`) };
        const key = leafKey(c, path);
        const width = widths[key] ?? seedWidth(c);
        if (c.fixed) return { ...c, width }; // fixed 列：定宽但不拖（保 sticky）
        return {
          ...c,
          width,
          onHeaderCell: () => ({ width, onResize: onResize(key) }),
        };
      }),
    [widths, onResize]
  );

  const wrappedColumns = useMemo(() => wrap(baseColumns), [wrap, baseColumns]);

  // 横向滚动宽度 = 各叶子列宽之和（拉宽后增大，列多时滚动不裁切）；widths 未填充时按默认兜底
  const totalWidth = useMemo(() => {
    const seedTotal = (cols: AnyColumn[], prefix = ""): number =>
      cols.reduce((sum, c, i) => {
        const path = `${prefix}${i}`;
        if (c.children?.length) return sum + seedTotal(c.children, `${path}-`);
        const key = leafKey(c, path);
        return sum + (widths[key] ?? seedWidth(c));
      }, 0);
    return seedTotal(baseColumns);
  }, [baseColumns, widths]);

  const mergedScroll = {
    ...(scroll || {}),
    x: Math.max(totalWidth, typeof scroll?.x === "number" ? scroll.x : 0) || "max-content",
  };

  // 每次渲染新建 components 对象会让 antd Table 认为表头/表体结构变了；按传入值记忆。
  const mergedComponents = useMemo(
    () => ({ ...components, header: { ...(components?.header as any), cell: ResizableTitle } }),
    [components],
  );

  return (
    <Table<T>
      {...rest}
      columns={wrappedColumns}
      scroll={mergedScroll}
      components={mergedComponents}
    />
  );
}
