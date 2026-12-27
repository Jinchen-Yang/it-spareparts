import { useMemo } from "react";
import { Navigate, useLocation } from "react-router-dom";
import findImage from "../../prototypes/model-parts/guide/find.webp";
import composeImage from "../../prototypes/model-parts/guide/compose.webp";
import exportImage from "../../prototypes/model-parts/guide/export.webp";
import manageImage from "../../prototypes/model-parts/guide/manage.webp";
import EmbeddedPage, { type PoolHost, type PoolView } from "../../prototypes/model-parts/EmbeddedPage";
import { readModelParts, readModelPartImages, exportModelParts } from "../api/model-parts";
import { useAuth } from "../auth/AuthContext";
import { shopUrl, unifiedMode } from "../deployment";

async function maintainInItsp(): Promise<never> {
  throw new Error("请在 itsp 使用有维护权限的账号保存归属。");
}

const host: PoolHost = {
  guideImages: { find: findImage, compose: composeImage, export: exportImage, manage: manageImage },
  read: signal => readModelParts<PoolView>(signal),
  images: async (partIds, signal) => {
    const { items } = await readModelPartImages(partIds, signal);
    return {
      items: items.map(item => ({
        ...item,
        thumbnailUrl: item.thumbnailUrl && shopUrl(item.thumbnailUrl),
        imageUrl: item.imageUrl && shopUrl(item.imageUrl),
      })),
    };
  },
  exportWorkbook: exportModelParts,
  candidates: maintainInItsp,
  command: maintainInItsp,
};

function UnifiedModelPartsPage() {
  const itsp = useAuth().mainAccess?.itsp === true;
  const { pathname, search, hash } = useLocation();
  // 共享页面以 host 标识登录上下文，普通重渲染时要保留估价草稿。
  const unifiedHost = useMemo<PoolHost>(() => ({
    ...host,
    read: async signal => ({
      ...await host.read(signal),
      canMaintain: false,
      maintenanceUrl: itsp ? "/model-parts" : null,
    }),
  }), [itsp]);

  // 旧书签有时使用查询串。共享页面从 hash 恢复筛选，向主站仅转发当前筛选。
  if (!hash && search) {
    const filters = new URLSearchParams();
    for (const [key, value] of new URLSearchParams(search)) {
      if (["model", "q", "pendingQ", "category", "group", "view"].includes(key)) filters.append(key, value);
    }
    if (filters.size) return <Navigate to={{ pathname, hash: "#" + filters }} replace />;
  }
  return <EmbeddedPage host={unifiedHost} />;
}

export default function ModelPartsPage() {
  return unifiedMode ? <UnifiedModelPartsPage /> : <EmbeddedPage host={host} />;
}
