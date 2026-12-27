import findImage from "../../prototypes/model-parts/guide/find.webp";
import composeImage from "../../prototypes/model-parts/guide/compose.webp";
import exportImage from "../../prototypes/model-parts/guide/export.webp";
import manageImage from "../../prototypes/model-parts/guide/manage.webp";
import EmbeddedPage, { type PoolHost, type PoolView } from "../../prototypes/model-parts/EmbeddedPage";
import { readModelParts, readModelPartImages, exportModelParts } from "../api/model-parts";

async function maintainInItsp(): Promise<never> {
  throw new Error("请在 itsp 使用有维护权限的账号保存归属。");
}

const host: PoolHost = {
  guideImages: { find: findImage, compose: composeImage, export: exportImage, manage: manageImage },
  read: signal => readModelParts<PoolView>(signal),
  images: readModelPartImages,
  exportWorkbook: exportModelParts,
  candidates: maintainInItsp,
  command: maintainInItsp,
};

export default function ModelPartsPage() {
  return <EmbeddedPage host={host} />;
}
