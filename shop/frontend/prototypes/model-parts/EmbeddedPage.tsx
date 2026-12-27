/// <reference types="vite/client" />
import { useCallback, useState } from "react";
import { createPortal } from "react-dom";
import LivePage, { type PoolHost } from "./LivePage";
import workbenchCss from "./workbench.css?inline";
import editorsCss from "./editors.css?inline";

export type { PoolHost, PoolView } from "./LivePage";

// 两套商城/主库壳层全局样式不同。共享页面沿用宿主 React 和账户，在自己的样式范围显示。
const styles = workbenchCss.replace(":root", ":host") + editorsCss + `
  :host { display: block; min-width: 0; }
  .pool-content { min-width: 0; font-size: 14px; line-height: 1.5; }
  .pool-content .workspace { max-width: none; padding-inline: 0; }
  .pool-content .page-heading { padding-top: 8px; }
`;

export default function EmbeddedPage({ host }: { host: PoolHost }) {
  const [root, setRoot] = useState<ShadowRoot | null>(null);
  const attach = useCallback((node: HTMLDivElement | null) => {
    if (node) setRoot(node.shadowRoot ?? node.attachShadow({ mode: "open" }));
  }, []);
  return <div ref={attach}>{root && createPortal(<>
    <style>{styles}</style>
    <div className="pool-content"><LivePage host={host} /></div>
  </>, root)}</div>;
}
