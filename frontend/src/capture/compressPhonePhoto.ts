const MAX_EDGE = 2560;
const JPEG_QUALITY = 0.88;

class PhotoCompressionError extends Error {}

function checkAbort(signal?: AbortSignal) {
  if (signal?.aborted) throw new DOMException("已取消照片处理", "AbortError");
}

/** 解码、编码仍可能完成；取消后忽略迟到回调，并立即交还控制权。 */
function nativeResult<T>(start: (complete: (value: T) => void, fail: (reason: unknown) => void) => void, signal?: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    let settled = false;
    const settle = (finish: () => void) => {
      if (settled) return;
      settled = true;
      signal?.removeEventListener("abort", abort);
      finish();
    };
    const abort = () => settle(() => reject(new DOMException("已取消照片处理", "AbortError")));
    if (signal?.aborted) { abort(); return; }
    signal?.addEventListener("abort", abort, { once: true });
    try {
      start((value) => settle(() => resolve(value)), (reason) => settle(() => reject(reason)));
    } catch (reason) {
      settle(() => reject(reason));
    }
  });
}

/** 仅用于手机照片；调用方负责输出文件的预览 URL，电脑上传保留原图。 */
export async function compressPhonePhoto(file: File, signal?: AbortSignal): Promise<File> {
  checkAbort(signal);
  let image: HTMLImageElement | undefined;
  let sourceUrl: string | undefined;
  let canvas: HTMLCanvasElement | undefined;

  function releaseImage() {
    if (image) {
      image.onload = null;
      image.onerror = null;
      image.removeAttribute("src");
      image = undefined;
    }
    if (sourceUrl) {
      URL.revokeObjectURL(sourceUrl);
      sourceUrl = undefined;
    }
  }

  try {
    const source = new Image();
    image = source;
    sourceUrl = URL.createObjectURL(file);
    const url = sourceUrl;
    await nativeResult<void>((complete, fail) => {
      source.onload = () => complete();
      source.onerror = () => fail(new PhotoCompressionError("浏览器无法读取这张照片，请重新拍摄或选择 JPEG、PNG、WebP 照片。"));
      source.src = url;
    }, signal);
    checkAbort(signal);

    // 浏览器的 img 解码会应用 EXIF 方向；不再手动旋转，避免二次旋转。
    const sourceWidth = source.naturalWidth;
    const sourceHeight = source.naturalHeight;
    if (!Number.isFinite(sourceWidth) || !Number.isFinite(sourceHeight) || sourceWidth <= 0 || sourceHeight <= 0) {
      throw new PhotoCompressionError("照片尺寸无效，请重新拍摄或选择其他照片。");
    }
    const scale = Math.min(1, MAX_EDGE / Math.max(sourceWidth, sourceHeight));
    const target = document.createElement("canvas");
    canvas = target;
    target.width = Math.max(1, Math.round(sourceWidth * scale));
    target.height = Math.max(1, Math.round(sourceHeight * scale));
    const context = target.getContext("2d", { alpha: false });
    if (!context) throw new PhotoCompressionError("当前浏览器无法处理照片，请换用其他浏览器后重试。");
    context.imageSmoothingEnabled = true;
    context.imageSmoothingQuality = "high";
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, target.width, target.height);
    context.drawImage(source, 0, 0, target.width, target.height);
    releaseImage();
    checkAbort(signal);

    const blob = await nativeResult<Blob | null>((complete) => target.toBlob(complete, "image/jpeg", JPEG_QUALITY), signal);
    checkAbort(signal);
    if (!blob || blob.size === 0) throw new PhotoCompressionError("照片压缩失败，请重新拍摄或选择其他照片。");
    if (blob.type !== "image/jpeg") throw new PhotoCompressionError("当前浏览器无法生成 JPEG 照片，请换用其他浏览器后重试。");
    const name = file.name.replace(/\.[^.]*$/, "") || "照片";
    return new File([blob], `${name}.jpg`, { type: "image/jpeg", lastModified: file.lastModified });
  } catch (reason) {
    checkAbort(signal);
    if (reason instanceof PhotoCompressionError) throw reason;
    throw new PhotoCompressionError("照片压缩失败，请重新拍摄或选择其他照片。");
  } finally {
    releaseImage();
    if (canvas) {
      canvas.width = 0;
      canvas.height = 0;
    }
  }
}
