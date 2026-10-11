"""PN 图片命名与展示顺序分离；编号由持 PN 行锁的调用方分配。"""

import re

from app.models import PN


def image_filename(pn: PN, file_no: int, extension: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", pn.pn_display).strip(" .")
    # 按字节限制避免 OSS 下载文件名与本地文件系统超过常见的 255 字节限制。
    safe = safe.encode("utf-8")[:180].decode("utf-8", errors="ignore") or "PN"
    return f"{safe}_{file_no}.{extension}"
