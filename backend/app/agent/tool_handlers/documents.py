"""上传文件的归属校验、内容读取与新文件生成。"""

from sqlalchemy.orm import Session

from app import security
from app.services import agent_files

_READ_ROWS_MAX = agent_files._MAX_READ_ROWS
_NO_ACCESS = {"error": "无权访问该文件（非本人上传/生成）"}

INSPECT_FILE = {
    "type": "function",
    "function": {
        "name": "inspect_file",
        "description": (
            "查看用户上传的 xlsx 结构：sheet 列表 + 每个 sheet 前几行原样数据(1-based 行号)。"
            "客户文件格式千变万化——由你自己判断表头在第几行、哪列是型号、哪列是数量，"
            "不要假设固定格式。"
        ),
        "parameters": {
            "type": "object",
            "properties": {"file_id": {"type": "string", "description": "上传时返回的 file_id"}},
            "required": ["file_id"],
        },
    },
}

READ_FILE_ROWS = {
    "type": "function",
    "function": {
        "name": "read_file_rows",
        "description": "分页读取 xlsx 行数据（1-based）。先 inspect_file 看结构再按需读取全部数据行。",
        "parameters": {
            "type": "object",
            "properties": {
                "file_id": {"type": "string"},
                "sheet": {"type": "string", "description": "sheet 名，省略=第一个"},
                "start_row": {"type": "integer", "description": "起始行(1-based)，默认1"},
                "max_rows": {"type": "integer",
                             "description": f"读取行数，默认50，最大{_READ_ROWS_MAX}"},
            },
            "required": ["file_id"],
        },
    },
}

WRITE_EXCEL = {
    "type": "function",
    "function": {
        "name": "write_excel",
        "description": (
            "写 Excel 并生成下载文件（绝不改写原上传件，总是产出新 file_id）。"
            "两种用法：①回填客户模板：传 base_file_id，在其副本上写（如在右侧空列追加"
            "'最近采购价/库存/备注'列头和数据，原格式保留）；②新建报价单：不传 base_file_id，"
            "自己规划表头和数据行。cells 用 1-based 行号 + 列字母(如 'G')或数字。"
            "完成后把返回的 download_url 告诉用户。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "base_file_id": {"type": "string", "description": "基于哪个上传文件回填，可省略"},
                "sheet": {"type": "string", "description": "sheet 名，省略=第一个；不存在则新建"},
                "cells": {
                    "type": "array",
                    "description": "[{row:3, col:'G', value:1700}, ...] 最多3000个",
                    "items": {
                        "type": "object",
                        "properties": {
                            "row": {"type": "integer"},
                            "col": {"type": ["string", "integer"]},
                            "value": {},
                        },
                        "required": ["row", "col"],
                    },
                },
                "output_name": {"type": "string", "description": "下载文件名，如 '报价单-XX公司.xlsx'"},
            },
            "required": ["cells"],
        },
    },
}

READ_DOCUMENT = {
    "type": "function",
    "function": {
        "name": "read_document",
        "description": (
            "读取上传文件的全部内容（Word/PDF/txt/Excel/图片均可）。整机配置拆解场景用它："
            "拿到文本后你自己判断里面有哪些设备/部件，按 品牌+型号+规格+数量 拆成清单。"
            "图片和扫描件 PDF 会自动走视觉识别（需配置视觉模型，未配置时返回提示）。"
            "Excel 若要按行列精确定位用 inspect_file/read_file_rows，要整体内容用本工具。"
        ),
        "parameters": {
            "type": "object",
            "properties": {"file_id": {"type": "string"}},
            "required": ["file_id"],
        },
    },
}

WRITE_REPORT = {
    "type": "function",
    "function": {
        "name": "write_report",
        "description": (
            "生成**美化** Excel 报表并返回下载链接（表头配色、边框、自适应列宽、金额格式、"
            "冻结表头、斑马纹；备注含'需确认'/'未找到'的行自动标橙/红）。"
            "整机拆解报价单、批量查价结果等用它（比 write_excel 好看）。"
            "headers=列名数组；rows=与列对齐的二维数组（每行一个数组）；money_cols=金额列的"
            "0基下标数组（会按千分位+两位小数格式化）。完成后把 download_url 告诉用户。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "报表标题，可省略，如 'XX公司整机配置报价单'"},
                "headers": {"type": "array", "items": {"type": "string"},
                            "description": "列名，如 ['序号','部件','品牌','型号','数量','匹配PN','近15天采购均价','库存','近期成交参考价','备注']"},
                "rows": {"type": "array", "items": {"type": "array"},
                         "description": "数据行，每行一个数组，顺序与 headers 对齐"},
                "money_cols": {"type": "array", "items": {"type": "integer"},
                               "description": "金额列的 0 基下标，如 [6,8]"},
                "output_name": {"type": "string", "description": "下载文件名"},
            },
            "required": ["headers", "rows"],
        },
    },
}


def _owns(ctx: security.UserContext, file_id: str | None) -> bool:
    """全量范围角色可跨用户访问，其他角色（含 readonly）仅可读取本人的文件。"""
    if not file_id:
        return True
    if ctx.role in security.FULL_SCOPE_ROLES:
        return True
    try:
        owner = agent_files.owner_of(file_id)
    except agent_files.FileError:
        # 文件不存在也按"无权"处理（TOOLS-4）：让"不存在"与"非本人"返回不可区分的拒绝，
        # 堵住用 12 位 file_id 探测他人文件是否存在的 oracle。全量角色已在上面提前放行。
        return False
    return owner == ctx.user_id


def _inspect_file(db: Session, args: dict, ctx: security.UserContext) -> dict:
    fid = str(args.get("file_id", ""))
    if not _owns(ctx, fid):
        return _NO_ACCESS
    return agent_files.inspect_file(fid)


def _read_file_rows(db: Session, args: dict, ctx: security.UserContext) -> dict:
    if not _owns(ctx, str(args.get("file_id", ""))):
        return _NO_ACCESS
    return agent_files.read_rows(
        str(args.get("file_id", "")), args.get("sheet"),
        int(args.get("start_row") or 1), int(args.get("max_rows") or 50))


def _write_excel(db: Session, args: dict, ctx: security.UserContext) -> dict:
    if not _owns(ctx, args.get("base_file_id")):   # 基于他人文件回填 = 变相读他人文件
        return _NO_ACCESS
    return agent_files.write_excel(
        args.get("base_file_id"), args.get("sheet"),
        args.get("cells") or [], args.get("output_name"), ctx.user_id)


def _read_document(db: Session, args: dict, ctx: security.UserContext) -> dict:
    fid = str(args.get("file_id", ""))
    if not _owns(ctx, fid):
        return _NO_ACCESS
    return agent_files.read_document(fid)


def _write_report(db: Session, args: dict, ctx: security.UserContext) -> dict:
    # 归属对称性（TOOLS-6）：本工具只新建报表、不读任何既有文件，故无需 _owns 校验
    # （对照 _write_excel：它有 base_file_id 回填 = 变相读他人文件，故必须 _owns）。
    # ⚠️ 若将来给 write_report 加 base_file_id 之类的"读既有文件"能力，必须同步补 _owns。
    headers = args.get("headers")
    rows = args.get("rows")
    if not isinstance(headers, list) or not headers:
        return {"error": "headers 需为非空数组"}
    if not isinstance(rows, list):
        return {"error": "rows 需为二维数组"}
    return agent_files.write_report(
        args.get("title"), [str(h) for h in headers], rows,
        args.get("output_name"), ctx.user_id,
        money_cols=args.get("money_cols") if isinstance(args.get("money_cols"), list) else None)
