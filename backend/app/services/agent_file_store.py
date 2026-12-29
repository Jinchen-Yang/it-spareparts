"""智能体文件持久化。上传件和新生成的文件分别记录真实创建者。"""

import json
import re
import uuid
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from app.config import get_settings

_FILE_ID = re.compile(r"^[a-f0-9]{12}$")
_MAX_UPLOAD_MB = 20
_TEXT_EXT = {"txt", "csv", "md"}
_IMG_EXT = {"jpg", "jpeg", "png", "webp", "bmp"}
_ALLOWED_EXT = {"xlsx", "docx", "pdf"} | _TEXT_EXT | _IMG_EXT


class FileError(Exception):
    """文件层业务错误（消息可直接回给模型/用户）。"""


def _dir() -> Path:
    # 必须落在持久卷内：生产的持久卷挂在 raw_file_dir(/app/data/raw)，放它的【子目录】才不会
    # 随容器重建被清空——否则每次部署/重启都会清掉 AI 生成的报价单，下载链接全部 404。
    # raw 导入文件是 raw_file_dir/{hash}.xlsx 平铺，agent_files 子目录与之不冲突。
    d = Path(get_settings().raw_file_dir) / "agent_files"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _meta_path(file_id: str) -> Path:
    return _dir() / f"{file_id}.meta.json"


def _ext_of(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _data_path(file_id: str, ext: str) -> Path:
    return _dir() / f"{file_id}.{ext}"


def normalized_file_id(file_id: str) -> str | None:
    """请求路径可能含任意文本，仅允许文件编号进入审计。"""
    fid = str(file_id or "").strip().lower()
    return fid if _FILE_ID.fullmatch(fid) else None


def _check_id(file_id: str) -> str:
    fid = normalized_file_id(file_id)
    if fid is None:
        raise FileError(f"非法 file_id: {file_id!r}")
    return fid


def _load_meta(file_id: str) -> dict:
    p = _meta_path(file_id)
    if not p.exists():
        raise FileError(f"文件不存在或已清理: {file_id}")
    meta = json.loads(p.read_text(encoding="utf-8"))
    if not _data_path(file_id, meta.get("ext", "")).exists():
        raise FileError(f"文件不存在或已清理: {file_id}")
    return meta


def _save_meta(file_id: str, meta: dict) -> None:
    _meta_path(file_id).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def save_upload(content: bytes, filename: str, operated_by: str | None) -> dict:
    """保存上传文件（多格式），返回 file_id + 类型/概览（供注入对话上下文）。"""
    ext = _ext_of(filename)
    if ext == "xls":
        raise FileError("不支持旧版 .xls，请用 Excel 另存为 .xlsx")
    if ext not in _ALLOWED_EXT:
        raise FileError(f"不支持的文件类型 .{ext}（支持：Excel/Word/PDF/txt/图片）")
    if len(content) > _MAX_UPLOAD_MB * 1024 * 1024:
        raise FileError(f"文件超过 {_MAX_UPLOAD_MB}MB 上限")

    file_id = uuid.uuid4().hex[:12]
    meta = {"filename": filename, "ext": ext, "kind": "upload",
            "operated_by": operated_by,
            "created_at": datetime.now(timezone.utc).isoformat()}

    if ext == "xlsx":
        # xlsx 校验可解析并带回 sheet 概览
        try:
            wb = load_workbook(BytesIO(content), read_only=True, data_only=True)
            meta["sheets"] = [{"name": ws.title, "n_rows": ws.max_row or 0,
                               "n_cols": ws.max_column or 0} for ws in wb.worksheets]
            wb.close()
        except Exception as exc:  # noqa: BLE001
            raise FileError(f"无法解析 xlsx（可能损坏，请用 Excel 重新另存）: {type(exc).__name__}") from exc

    _data_path(file_id, ext).write_bytes(content)
    _save_meta(file_id, meta)
    out = {"file_id": file_id, "filename": filename, "ext": ext,
           "file_kind": ("表格" if ext == "xlsx" else "Word" if ext == "docx"
                         else "PDF" if ext == "pdf" else "图片" if ext in _IMG_EXT else "文本")}
    if "sheets" in meta:
        out["sheets"] = meta["sheets"]
    return out


def _new_file(meta_extra: dict, operated_by: str | None, name: str) -> tuple[str, dict]:
    file_id = uuid.uuid4().hex[:12]
    if not name.lower().endswith(".xlsx"):
        name += ".xlsx"
    meta = {"filename": name, "ext": "xlsx", "kind": "generated", "operated_by": operated_by,
            "created_at": datetime.now(timezone.utc).isoformat(), **meta_extra}
    return file_id, meta


def owner_of(file_id: str) -> str | None:
    """文件创建者（save_upload/_new_file 时记的 operated_by）；文件不存在抛 FileError。归属校验用。"""
    return _load_meta(_check_id(file_id)).get("operated_by")


def get_download(file_id: str) -> tuple[Path, str]:
    """下载定位：返回 (路径, 文件名)。归属校验在 API 层（见 api/agent.download）。"""
    fid = _check_id(file_id)
    meta = _load_meta(fid)
    return _data_path(fid, meta.get("ext", "xlsx")), meta.get("filename", f"{fid}.xlsx")
