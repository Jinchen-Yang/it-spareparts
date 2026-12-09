import EmbeddedPage, { type PoolHost, type PoolView } from "../../prototypes/model-parts/EmbeddedPage";
import { readModelParts, readModelPartImages, exportModelParts } from "../api/model-parts";

async function maintainInItsp(): Promise<never> {
  throw new Error("请在 itsp 使用有维护权限的账号保存归属。");
}

const host: PoolHost = {
  read: signal => readModelParts<PoolView>(signal),
  images: readModelPartImages,
  exportWorkbook: exportModelParts,
  candidates: maintainInItsp,
  command: maintainInItsp,
};

export default function ModelPartsPage() {
  return <EmbeddedPage host={host} />;
}
