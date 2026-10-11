import { describe, expect, it } from "vitest";
import { exportableImages, imageBatches } from "../uploads/exportSelection";
import { gallery, options, photo } from "./export-fixtures";

describe("图片导出选择", () => {
  it("好件排除瑕疵，坏件包含瑕疵，两者排除候选和软删除且保持图库顺序", () => {
    expect(exportableImages([...gallery].reverse(), "good").map((image) => image.id)).toEqual(["front", "back"]);
    expect(exportableImages([...gallery].reverse(), "bad").map((image) => image.id)).toEqual(["front", "back", "defect"]);
  });
  it("按一次任务的数量和体积划分可选子集，不截断图片且保留原顺序", () => {
    const images = [photo("1", 0), photo("2", 1), photo("3", 2), photo("4", 3), photo("5", 4)];
    const result = imageBatches(images, { ...options.limits, max_images: 3, max_bytes: 2 * 1024 * 1024 });
    expect(result.map((batch) => batch.map((image) => image.id))).toEqual([["1", "2"], ["3", "4"], ["5"]]);
  });
});
