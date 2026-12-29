"""智能体文件服务的稳定入口。

API 和工具调用方在取得内容之前核对文件归属。保留同一异常类型和
工具行数上限，上传与报表均写入独立文件，原始上传件只读。
"""

# 为旧调用保留显式导入路径。新调用方只依赖下方列出的公开接口。
from app.services.agent_file_cells import (
    _CELL_TRUNC as _CELL_TRUNC,
    _cell_str as _cell_str,
    _col_index as _col_index,
    _require_xlsx as _require_xlsx,
)
from app.services.agent_file_export import (
    _BAD_FILL as _BAD_FILL,
    _BAD_KW as _BAD_KW,
    _BORDER as _BORDER,
    _HEADER_FILL as _HEADER_FILL,
    _HEADER_FONT as _HEADER_FONT,
    _MAX_WRITE_CELLS as _MAX_WRITE_CELLS,
    _THIN as _THIN,
    _TITLE_FONT as _TITLE_FONT,
    _WARN_FILL as _WARN_FILL,
    _WARN_KW as _WARN_KW,
    _ZEBRA_FILL as _ZEBRA_FILL,
    _grayscale_u16 as _grayscale_u16,
    write_excel,
    write_report,
)
from app.services.agent_file_read import (
    _DOC_CHAR_CAP as _DOC_CHAR_CAP,
    _MAX_READ_ROWS as _MAX_READ_ROWS,
    _PREVIEW_COLS as _PREVIEW_COLS,
    _PREVIEW_ROWS as _PREVIEW_ROWS,
    _read_docx as _read_docx,
    _read_image_or_scanned as _read_image_or_scanned,
    _read_pdf as _read_pdf,
    inspect_file,
    preview,
    read_document,
    read_rows,
)
from app.services.agent_file_store import (
    _ALLOWED_EXT as _ALLOWED_EXT,
    _FILE_ID as _FILE_ID,
    _IMG_EXT as _IMG_EXT,
    _MAX_UPLOAD_MB as _MAX_UPLOAD_MB,
    _TEXT_EXT as _TEXT_EXT,
    FileError,
    _check_id as _check_id,
    _data_path as _data_path,
    _dir as _dir,
    _ext_of as _ext_of,
    _load_meta as _load_meta,
    _meta_path as _meta_path,
    _new_file as _new_file,
    _save_meta as _save_meta,
    get_download,
    normalized_file_id,
    owner_of,
    save_upload,
)

__all__ = [
    "FileError",
    "get_download",
    "inspect_file",
    "normalized_file_id",
    "owner_of",
    "preview",
    "read_document",
    "read_rows",
    "save_upload",
    "write_excel",
    "write_report",
]
